"""动漫管理：扫描两个根目录 → 构建索引 → 搜索 / 在线元数据。

设计要点：

* **扫描只读**：遍历番剧 / 剧场版根目录，把每个顶层文件夹当作一部作品，
  清点全部文件与空目录，不打开容器、不写任何文件。
* **构建写独立的索引 JSON**：在扫描结果上做资源分类，解析 MKV / MP4 的内嵌
  字幕与音轨、配对同名的外挂字幕 / 独立音轨，把 CD 专辑按目录归并成资源。
  构建分两种：``local`` 纯本地规则；``ai`` 在本地结果上请大模型补全标题
  （中文 / 日文 / 罗马音）并纠正拿不准的视频类型。索引不存进 config.json。
* **在线元数据**由单独的按钮触发（Bangumi），封面缓存到索引同级的 covers/。
* 索引 JSON 只依赖标准库，结构稳定，后续可视化直接读它即可。
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from .. import __version__
from . import config as config_mod
from . import fs, llm, media, mkv, mp4, subcheck, subsearch

LogFn = Callable[[str], None] | None

INDEX_VERSION = 1
INDEX_DIR_NAME = "library"
INDEX_FILE_NAME = "index.json"
COVERS_DIR_NAME = "covers"

CATEGORY_TV = "tv"
CATEGORY_MOVIE = "movie"
CATEGORY_LABELS = {CATEGORY_TV: "番剧", CATEGORY_MOVIE: "剧场版"}
CATEGORY_KEYS = (CATEGORY_TV, CATEGORY_MOVIE)

# ------------------------------------------------------------------ 资源类型

TYPE_EPISODE = "episode"
TYPE_MOVIE = "movie"
TYPE_OVA = "ova"
TYPE_SP = "sp"
TYPE_NC = "nc"
TYPE_PV = "pv"
TYPE_CM = "cm"
TYPE_MENU = "menu"
TYPE_MINI = "mini"
TYPE_REMIX = "remix"
TYPE_MUSIC = "music"
TYPE_IV = "iv"
TYPE_DRAMA = "drama"
TYPE_UNKNOWN = "unknown_video"
TYPE_CD = "cd"

TYPE_LABELS: dict[str, str] = {
    TYPE_EPISODE: "正片",
    TYPE_MOVIE: "剧场版",
    TYPE_OVA: "OVA/OAD",
    TYPE_SP: "SP/特典",
    TYPE_NC: "NC",
    TYPE_PV: "PV/预告",
    TYPE_CM: "CM/广告",
    TYPE_MENU: "Menu/菜单",
    TYPE_MINI: "迷你动画",
    TYPE_REMIX: "Remix",
    TYPE_MUSIC: "音乐影像",
    TYPE_IV: "IV",
    TYPE_DRAMA: "Drama",
    TYPE_UNKNOWN: "未知视频",
    TYPE_CD: "CD/音乐专辑",
}

_TYPE_TAGS: dict[str, str] = {
    TYPE_OVA: "OVA",
    TYPE_SP: "SP",
    TYPE_NC: "NC",
    TYPE_PV: "PV",
    TYPE_CM: "CM",
    TYPE_MENU: "Menu",
    TYPE_MINI: "迷你",
    TYPE_REMIX: "Remix",
    TYPE_MUSIC: "Music",
    TYPE_IV: "IV",
    TYPE_DRAMA: "Drama",
}

_KIND_TO_TYPE = {
    media.KIND_NORMAL: TYPE_EPISODE,
    media.KIND_MOVIE: TYPE_MOVIE,
    media.KIND_MINI: TYPE_MINI,
    media.KIND_OVA: TYPE_OVA,
    media.KIND_SP: TYPE_SP,
    media.KIND_NC: TYPE_NC,
    media.KIND_PV: TYPE_PV,
    media.KIND_CM: TYPE_CM,
    media.KIND_MENU: TYPE_MENU,
    media.KIND_REMIX: TYPE_REMIX,
    media.KIND_MUSIC: TYPE_MUSIC,
    media.KIND_IV: TYPE_IV,
    media.KIND_DRAMA: TYPE_DRAMA,
}

VIDEO_TYPES = tuple(TYPE_LABELS)  # 允许 AI 判定的视频类型
_AI_ALLOWED_TYPES = frozenset(VIDEO_TYPES) - {TYPE_CD}

_TYPE_ORDER = {
    TYPE_EPISODE: 0,
    TYPE_MOVIE: 1,
    TYPE_MINI: 2,
    TYPE_OVA: 3,
    TYPE_SP: 4,
    TYPE_NC: 5,
    TYPE_PV: 6,
    TYPE_CM: 7,
    TYPE_REMIX: 8,
    TYPE_MUSIC: 9,
    TYPE_IV: 10,
    TYPE_DRAMA: 11,
    TYPE_MENU: 12,
    TYPE_UNKNOWN: 13,
    TYPE_CD: 14,
}

ACCESSORY_LABELS: dict[str, str] = {
    "subtitle": "外挂字幕",
    "audio": "独立音轨",
    "font": "字体",
    "image": "图片/扫描图",
    "archive": "压缩包",
    "torrent": "种子",
    "text": "文本",
    "other": "其他",
}

VIDEO_EXTS: tuple[str, ...] = (
    ".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".mov", ".webm", ".wmv", ".flv", ".rmvb", ".m4v",
)
SUBtitle_EXTS = subcheck.EXTERNAL_EXTS
AUDIO_TRACK_EXTS: tuple[str, ...] = (
    ".flac", ".mp3", ".wav", ".ape", ".m4a", ".ogg", ".opus", ".aac", ".wv", ".dsf", ".aiff", ".aif",
)
FONT_EXTS: tuple[str, ...] = (".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2")
IMAGE_EXTS: tuple[str, ...] = (
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".avif",
)
ARCHIVE_EXTS: tuple[str, ...] = (".zip", ".rar", ".7z", ".tar", ".gz", ".iso")
TEXT_EXTS: tuple[str, ...] = (
    ".txt", ".log", ".cue", ".mhtml", ".html", ".htm", ".nfo", ".sfv", ".md5",
    ".xml", ".json", ".md", ".url", ".ini", ".yaml", ".yml",
)
_SUB_DIR_NAMES = frozenset(subcheck.SUB_DIR_NAMES) | {"subtitles", "subtitle"}


class MetadataError(RuntimeError):
    """在线元数据请求失败，消息可直接展示给用户。"""


# ------------------------------------------------------------------ 通用小工具


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _log(log: LogFn, message: str) -> None:
    if log is not None:
        log(message)


def human_size(size: float) -> str:
    """把字节数写成 1.2 GB 这样的短文本。"""
    value = float(size or 0)
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _norm_title(text: str) -> str:
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def _ext(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def _first_bracket(name: str) -> str:
    match = re.match(r"^\[([^\[\]]+)\]", name)
    return match.group(1).strip() if match else ""


_RESOLUTION_RE = re.compile(
    r"(?<![0-9A-Za-z])(2160[pP]|1080[pP]|720[pP]|480[pP]|4[kK]|8[kK])(?![0-9A-Za-z])"
)


def _resolution_of(name: str) -> str:
    match = _RESOLUTION_RE.search(name)
    if match:
        token = match.group(1).upper()
        if token == "4K":
            return "2160P"
        if token == "8K":
            return "4320P"
        return token
    match = re.search(r"\d{3,4}\s*[xX]\s*(\d{3,4})", name)
    if match:
        return f"{match.group(1)}P"
    if re.search(r"(?<![0-9A-Za-z])4[Kk](?![0-9A-Za-z])", name):
        return "2160P"
    return ""


def _channels_of(name: str) -> str:
    match = re.search(r"(?<!\d)(\d\.\d)\s*ch\b", name, re.IGNORECASE)
    return f"{match.group(1)}ch" if match else ""


def _label_for(vtype: str, episode: int | None, season: int | None) -> str:
    if vtype == TYPE_EPISODE:
        if episode is not None:
            if season is not None:
                return f"S{season:02d}E{episode:02d}"
            return f"{episode:02d}"
        return "正片"
    if vtype == TYPE_MOVIE:
        return "剧场版"
    tag = _TYPE_TAGS.get(vtype, "")
    if tag and episode is not None:
        return f"{tag}{episode:02d}"
    return TYPE_LABELS.get(vtype, vtype)


# ------------------------------------------------------------------ 索引文件位置


def default_index_path() -> Path:
    return config_mod.app_dir() / INDEX_DIR_NAME / INDEX_FILE_NAME


def resolve_index_path(raw: str | os.PathLike[str] | None = None) -> Path:
    """配置里记的索引路径（留空用默认位置）。"""
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return default_index_path()
    return Path(os.path.expandvars(os.path.expanduser(text)))


def normalize_index_setting(raw: str) -> tuple[str, str]:
    """校对设置页填的索引路径，返回 (存进配置的值, 错误说明)。空值表示默认位置。"""
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        return "", ""
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute():
        return "", "索引文件要填绝对路径，例如 D:\\minxi\\index.json，或留空使用默认位置。"
    if text.endswith(("\\", "/")) or path.is_dir():
        path = path / INDEX_FILE_NAME
    elif path.suffix == "":
        path = path.with_name(path.name + ".json")
    if path.suffix.lower() != ".json":
        return "", "索引文件要以 .json 结尾。"
    return str(path), ""


def covers_dir_for(index_file: str | os.PathLike[str] | None = None) -> Path:
    return resolve_index_path(index_file).parent / COVERS_DIR_NAME


def cover_path(index_file: str | os.PathLike[str] | None, metadata: dict | None) -> Path | None:
    """元数据封面在本地缓存的路径（没有就返回 None）。"""
    if not metadata:
        return None
    rel = metadata.get("cover_file") or ""
    if not rel:
        return None
    path = resolve_index_path(index_file).parent / rel
    return path if path.is_file() else None


def load_index(raw: str | os.PathLike[str] | None = None) -> dict | None:
    """读取索引；不存在、损坏或结构不对时返回 None，不抛异常。"""
    path = resolve_index_path(raw)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("works"), list):
        return None
    return data


def save_index(library: dict, raw: str | os.PathLike[str] | None = None) -> Path:
    """原子写入索引（先写临时文件再替换），返回实际路径。"""
    path = resolve_index_path(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(
        json.dumps(library, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    os.replace(temp, path)
    return path


# ------------------------------------------------------------------ 扫描（只读）


def _scan_work(work_dir: Path, category: str) -> dict:
    work_id = f"{category}:{work_dir.name}"
    files: list[dict] = []
    empty_dirs: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(work_dir):
            dirnames.sort(key=lambda name: fs.natural_key(name.casefold()))
            filenames.sort(key=lambda name: fs.natural_key(name.casefold()))
            current = Path(dirpath)
            rel_dir = current.relative_to(work_dir).as_posix()
            if not dirnames and not filenames and rel_dir != ".":
                empty_dirs.append(rel_dir)
                continue
            for name in filenames:
                full = current / name
                try:
                    stat = full.stat()
                except OSError:
                    continue
                rel = name if rel_dir == "." else f"{rel_dir}/{name}"
                files.append(
                    {
                        "rel": rel,
                        "name": name,
                        "ext": _ext(name),
                        "size": int(stat.st_size),
                        "mtime": float(stat.st_mtime),
                    }
                )
    except OSError:
        pass
    files.sort(key=lambda item: fs.natural_key(item["rel"].casefold()))
    empty_dirs.sort(key=lambda rel: fs.natural_key(rel.casefold()))
    return {
        "id": work_id,
        "category": category,
        "title": work_dir.name,
        "folder": work_dir.name,
        "path": str(work_dir),
        "files": files,
        "empty_dirs": empty_dirs,
    }


def scan(tv_root: str, movie_root: str, *, log: LogFn = None) -> dict:
    """只读扫描两个根目录，清点所有文件资产与空目录。"""
    roots = {"tv": (tv_root or "").strip(), "movie": (movie_root or "").strip()}
    result: dict = {
        "scanned_at": _iso_now(),
        "roots": roots,
        "works": [],
        "problems": [],
    }
    for category in CATEGORY_KEYS:
        label = CATEGORY_LABELS[category]
        raw = roots[category]
        if not raw:
            result["problems"].append(f"还没有在设置里填写{label}根目录。")
            continue
        root = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not root.is_dir():
            result["problems"].append(f"{label}根目录不存在：{root}")
            continue
        _log(log, f"扫描{label}根目录：{root}")
        try:
            children = sorted(
                (item for item in root.iterdir() if item.is_dir()),
                key=lambda item: fs.natural_key(item.name.casefold()),
            )
        except OSError as exc:
            result["problems"].append(f"读取{label}根目录失败：{exc}")
            continue
        for work_dir in children:
            result["works"].append(_scan_work(work_dir, category))
    result["summary"] = _scan_stats(result)
    return result


def _scan_stats(scan_result: dict) -> dict:
    by_category = {
        cat: {"works": 0, "files": 0, "size": 0} for cat in CATEGORY_KEYS
    }
    ext_counts: dict[str, int] = {}
    total_files = 0
    total_size = 0
    for work in scan_result.get("works", []):
        cat = work.get("category", CATEGORY_TV)
        bucket = by_category.setdefault(cat, {"works": 0, "files": 0, "size": 0})
        bucket["works"] += 1
        for item in work.get("files", []):
            size = int(item.get("size") or 0)
            bucket["files"] += 1
            bucket["size"] += size
            total_files += 1
            total_size += size
            ext = item.get("ext") or "(无后缀)"
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
    return {
        "works": len(scan_result.get("works", [])),
        "files": total_files,
        "size": total_size,
        "by_category": by_category,
        "ext_counts": dict(sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def scan_summary(scan_result: dict) -> str:
    stats = scan_result.get("summary") or _scan_stats(scan_result)
    cats = stats.get("by_category", {})
    tv = cats.get(CATEGORY_TV, {"works": 0})
    movie = cats.get(CATEGORY_MOVIE, {"works": 0})
    text = (
        f"{stats.get('works', 0)} 部作品（番剧 {tv.get('works', 0)} / 剧场版 {movie.get('works', 0)}）"
        f" · {stats.get('files', 0)} 个文件 · {human_size(stats.get('size', 0))}"
    )
    problems = scan_result.get("problems") or []
    if problems:
        text += f" · {len(problems)} 个提示"
    return text


# ------------------------------------------------------------------ 工作区构建


class _StemIndex:
    """按文件名主干匹配同名外挂字幕 / 独立音轨（与 subcheck 里的做法一致）。"""

    def __init__(self, rels: list[str]) -> None:
        pairs = sorted((PurePosixPath(rel).stem.casefold(), rel) for rel in rels)
        self._keys = [key for key, _ in pairs]
        self._rels = [rel for _, rel in pairs]

    def match(self, video_stem: str) -> list[str]:
        stem = video_stem.casefold()
        found: list[str] = []
        for key, rel in zip(self._keys, self._rels):
            if key == stem or key.startswith(stem + ".") or key.startswith(stem + " "):
                found.append(rel)
        return found


def _apply_container(base: dict, info: mkv.MkvInfo) -> dict:
    """把 mkv / mp4 解析出的轨道信息填进资源字段（两种容器接口一致）。"""
    base["container_parsed"] = True
    if info.error:
        base["container_error"] = info.error
        return base
    base["embedded_subtitles"] = [
        {
            "codec": track.codec_label,
            "lang": track.lang_label,
            "lang_code": track.lang_code,
            "name": track.name,
            "forced": track.forced,
            "default": track.default,
        }
        for track in info.subtitles
    ]
    base["audio_tracks"] = [
        {
            "codec": track.codec_label,
            "lang": track.lang_label,
            "name": track.name,
        }
        for track in info.audios
    ]
    base["video_track_count"] = len(info.videos)
    return base


def _container_info(abs_path: Path, ext: str) -> dict:
    base = {
        "container": ext.lstrip("."),
        "container_parsed": False,
        "container_error": "",
        "container_note": "",
        "embedded_subtitles": [],
        "audio_tracks": [],
        "video_track_count": 0,
    }
    if ext in (".mkv", ".webm"):
        return _apply_container(base, mkv.read_info(abs_path))
    if ext in (".mp4", ".m4v", ".mov"):
        return _apply_container(base, mp4.read_info(abs_path))
    return base


def _subtitle_entry(item: dict, sub: subcheck.ExternalSub) -> dict:
    return {
        "rel": item["rel"],
        "name": item["name"],
        "ext": item["ext"],
        "size": item["size"],
        "labels": list(sub.labels),
        "flags": list(sub.flags),
    }


_SEASON_EP_DOT = re.compile(
    r"第\s*([0-9一二三四五六七八九十两]+)\s*[季期部][\s._\-]*(\d{1,3})(?=\D|$)"
)
_DASH_EP_RES = re.compile(
    r"[-–—]\s*(\d{1,3})(?=\s+\d{3,4}(?:[pP]|[xX]\d{2,4}))"
)
_SPECIAL_WORD = re.compile(r"特别篇|特別篇|特别编|特別編|番外篇")


def _supplement_video(
    name: str,
    vtype: str,
    episode: int | None,
    season: int | None,
    category: str,
) -> tuple[str, int | None, int | None]:
    """media.py 没覆盖到的常见写法（只影响动漫管理，不改动其它工具）。"""
    stem = PurePosixPath(name).stem
    if category == CATEGORY_TV and vtype in (TYPE_EPISODE, TYPE_UNKNOWN):
        if episode is None:
            match = _SEASON_EP_DOT.search(stem)
            if match:
                season_no = media.cn_to_int(match.group(1))
                episode_no = int(match.group(2))
                if season_no and episode_no:
                    return TYPE_EPISODE, episode_no, season_no
            match = _DASH_EP_RES.search(stem)
            if match:
                return TYPE_EPISODE, int(match.group(1)), season
        if vtype == TYPE_UNKNOWN and _SPECIAL_WORD.search(stem):
            return TYPE_SP, episode, season
    return vtype, episode, season


def _video_resource(
    item: dict,
    *,
    category: str,
    work_id: str,
    work_path: str,
) -> dict:
    abs_path = Path(work_path) / item["rel"]
    parsed = media.parse(abs_path)
    kind = parsed.kind
    episode = parsed.episode
    season = parsed.season
    vtype = _KIND_TO_TYPE.get(kind, TYPE_EPISODE)
    if kind == media.KIND_NORMAL:
        if category == CATEGORY_MOVIE:
            vtype = TYPE_MOVIE
            episode, season = None, None
        elif episode is not None:
            vtype = TYPE_EPISODE
        else:
            vtype = TYPE_UNKNOWN
    elif vtype == TYPE_MOVIE:
        episode, season = None, None
    vtype, episode, season = _supplement_video(
        item["name"], vtype, episode, season, category
    )
    container = _container_info(abs_path, item["ext"])
    resource = {
        "id": f"{work_id}|{item['rel']}",
        "kind": "video",
        "type": vtype,
        "type_label": TYPE_LABELS.get(vtype, vtype),
        "type_source": "rule",
        "rel": item["rel"],
        "name": item["name"],
        "ext": item["ext"],
        "size": item["size"],
        "mtime": item["mtime"],
        "episode": episode,
        "season": season,
        "label": _label_for(vtype, episode, season),
        "group": _first_bracket(item["name"]),
        "resolution": _resolution_of(item["name"]),
        "external_subtitles": [],
        "audio_sidecars": [],
    }
    resource.update(container)
    return resource


def _accessory_type(rel: str, ext: str) -> str:
    name = PurePosixPath(rel).name.casefold()
    parents = [part.casefold() for part in PurePosixPath(rel).parts[:-1]]
    if ext in FONT_EXTS:
        return "font"
    if any(part in {"fonts", "font"} for part in parents):
        return "font"
    if ext in IMAGE_EXTS:
        return "image"
    if ext == ".torrent":
        return "torrent"
    if ext in ARCHIVE_EXTS:
        if "font" in name:
            return "font"
        return "archive"
    if ext in TEXT_EXTS:
        return "text"
    return "other"


def _resource_sort_key(resource: dict) -> tuple:
    return (
        _TYPE_ORDER.get(resource.get("type", ""), 50),
        resource.get("season") if resource.get("season") is not None else 0,
        resource.get("episode") if resource.get("episode") is not None else 9999,
        fs.natural_key(str(resource.get("name", "")).casefold()),
        fs.natural_key(str(resource.get("rel", "")).casefold()),
    )


def _work_stats(
    resources: list[dict],
    accessories: list[dict],
    *,
    total_size: int,
    video_size: int,
    file_count: int,
) -> dict:
    videos = [r for r in resources if r.get("kind") == "video"]
    return {
        "resource_count": len(resources),
        "video_count": len(videos),
        "episode_count": sum(1 for r in videos if r["type"] == TYPE_EPISODE),
        "movie_count": sum(1 for r in videos if r["type"] == TYPE_MOVIE),
        "extra_video_count": sum(
            1 for r in videos if r["type"] not in (TYPE_EPISODE, TYPE_MOVIE)
        ),
        "unknown_count": sum(1 for r in videos if r["type"] == TYPE_UNKNOWN),
        "cd_album_count": sum(1 for r in resources if r.get("kind") == "cd"),
        "accessory_count": len(accessories),
        "subtitle_video_count": sum(
            1
            for r in videos
            if r.get("embedded_subtitles") or r.get("external_subtitles")
        ),
        "total_size": total_size,
        "video_size": video_size,
        "file_count": file_count,
    }


def _refresh_work_stats(work: dict) -> None:
    old = work.get("stats") or {}
    work["stats"] = _work_stats(
        work.get("resources", []),
        work.get("accessories", []),
        total_size=int(old.get("total_size", 0)),
        video_size=int(old.get("video_size", 0)),
        file_count=int(old.get("file_count", 0)),
    )


def _chapter_hints(empty_dirs: Iterable[str]) -> list[dict]:
    hints: list[dict] = []
    for rel in empty_dirs:
        name = PurePosixPath(rel).name
        match = re.match(r"^(\d{1,3})[\s._\-、:：]*(.+)$", name)
        if not match:
            continue
        hints.append(
            {
                "episode": int(match.group(1)),
                "name": match.group(2).strip(),
                "rel": rel,
            }
        )
    hints.sort(key=lambda item: (item["episode"], item["name"]))
    return hints


def _build_work(scan_work: dict, old_work: dict | None) -> dict:
    category = scan_work.get("category", CATEGORY_TV)
    work_id = scan_work["id"]
    work_path = scan_work["path"]
    files: list[dict] = scan_work.get("files", [])
    title = scan_work["title"]

    video_files: list[dict] = []
    subtitle_files: list[dict] = []
    mka_files: list[dict] = []
    audio_files: list[dict] = []
    other_files: list[dict] = []
    for item in files:
        ext = item.get("ext", "")
        if ext == ".mka":
            mka_files.append(item)
        elif ext in VIDEO_EXTS:
            video_files.append(item)
        elif ext in SUBtitle_EXTS:
            subtitle_files.append(item)
        elif ext in AUDIO_TRACK_EXTS:
            audio_files.append(item)
        else:
            other_files.append(item)

    sub_index = _StemIndex([item["rel"] for item in subtitle_files])
    mka_index = _StemIndex([item["rel"] for item in mka_files])
    sub_by_rel = {item["rel"]: item for item in subtitle_files}
    mka_by_rel = {item["rel"]: item for item in mka_files}
    taken_subs: set[str] = set()
    taken_mka: set[str] = set()

    resources: list[dict] = []
    for item in video_files:
        resource = _video_resource(
            item, category=category, work_id=work_id, work_path=work_path
        )
        stem = PurePosixPath(item["rel"]).stem
        for rel in sub_index.match(stem):
            if rel in taken_subs:
                continue
            taken_subs.add(rel)
            sub = subcheck.external_sub(Path(rel))
            resource["external_subtitles"].append(_subtitle_entry(sub_by_rel[rel], sub))
        for rel in mka_index.match(stem):
            if rel in taken_mka:
                continue
            taken_mka.add(rel)
            sidecar = mka_by_rel[rel]
            resource["audio_sidecars"].append(
                {
                    "rel": rel,
                    "name": sidecar["name"],
                    "ext": sidecar["ext"],
                    "size": sidecar["size"],
                    "channels": _channels_of(sidecar["name"]),
                }
            )
        resources.append(resource)

    # CD 专辑：同一个目录下的音轨文件归为一张专辑
    albums: dict[str, list[dict]] = {}
    for item in audio_files:
        parent = PurePosixPath(item["rel"]).parent.as_posix()
        albums.setdefault(parent, []).append(item)
    album_by_dir: dict[str, str] = {}
    for parent, tracks in albums.items():
        tracks.sort(key=lambda track: fs.natural_key(track["name"].casefold()))
        album_name = title if parent == "." else PurePosixPath(parent).name
        album_id = f"{work_id}|cd:{parent}"
        album_by_dir[parent] = album_id
        resources.append(
            {
                "id": album_id,
                "kind": "cd",
                "type": TYPE_CD,
                "type_label": TYPE_LABELS[TYPE_CD],
                "type_source": "folder",
                "rel": parent,
                "name": album_name,
                "size": sum(int(track["size"]) for track in tracks),
                "mtime": max(float(track["mtime"]) for track in tracks),
                "track_count": len(tracks),
                "tracks": [
                    {
                        "rel": track["rel"],
                        "name": track["name"],
                        "ext": track["ext"],
                        "size": track["size"],
                    }
                    for track in tracks
                ],
            }
        )

    resources.sort(key=_resource_sort_key)

    # 附属文件：没配到视频的外挂字幕 / 独立音轨，以及字体、图片、种子等
    accessories: list[dict] = []

    def _add_accessory(item: dict, atype: str, attached_to: str | None = None) -> None:
        rel = item["rel"]
        parent_parts = PurePosixPath(rel).parents
        album_id = None
        for parent in parent_parts:
            key = parent.as_posix()
            if key in album_by_dir:
                album_id = album_by_dir[key]
                break
        accessories.append(
            {
                "id": f"{work_id}|{rel}",
                "kind": "accessory",
                "type": atype,
                "type_label": ACCESSORY_LABELS.get(atype, atype),
                "rel": rel,
                "name": item["name"],
                "ext": item["ext"],
                "size": item["size"],
                "mtime": item["mtime"],
                "attached_to": attached_to or album_id,
            }
        )

    for item in subtitle_files:
        if item["rel"] not in taken_subs:
            _add_accessory(item, "subtitle", attached_to=None)
    for item in mka_files:
        if item["rel"] not in taken_mka:
            _add_accessory(item, "audio", attached_to=None)
            accessories[-1]["channels"] = _channels_of(item["name"])
    for item in other_files:
        _add_accessory(item, _accessory_type(item["rel"], item["ext"]), attached_to=None)
    accessories.sort(key=lambda acc: fs.natural_key(acc["rel"].casefold()))

    total_size = sum(int(item["size"]) for item in files)
    video_size = sum(int(item["size"]) for item in video_files)

    metadata = None
    if old_work and isinstance(old_work.get("metadata"), dict):
        metadata = copy.deepcopy(old_work["metadata"])

    work = {
        "id": work_id,
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, category),
        "title": title,
        "folder": scan_work.get("folder", title),
        "path": work_path,
        "metadata": metadata,
        "ai": None,
        "chapter_hints": _chapter_hints(scan_work.get("empty_dirs", [])),
        "resources": resources,
        "accessories": accessories,
    }
    # 多季番剧拆出来的季度作品：记录所属系列与季标，供仓库详情切换季度用
    if scan_work.get("series_id"):
        for key in _SERIES_FIELDS:
            work[key] = scan_work.get(key)
    work["stats"] = _work_stats(
        resources,
        accessories,
        total_size=total_size,
        video_size=video_size,
        file_count=len(files),
    )
    return work


# ------------------------------------------------------------------ 多季番剧拆分


_SERIES_FIELDS = ("series_id", "series_title", "season", "season_label", "season_index")

# 附属内容目录（花絮 / 特典 / 广告 / 演唱会等）：不当作一季，文件归到正传那部
_SEASON_EXTRA_DIR = re.compile(
    r"(?:^|[\s._\-\[(（&+/])(?:sps?|specials?|bonus|extras?|cms?|ncs?|ncop|nced|oped|op|ed|"
    r"pvs?|previews?|menus?|live|events?|concerts?|music|ost|scans?|artbooks?|cds?|cd_album)"
    r"(?=$|[\s._\-\])）&+/])"
    r"|特典|映像|预告|花絮|访谈|原画|设定|广告|番宣|台词本?|台本|分镜|絵コンテ|演唱会",
    re.IGNORECASE,
)

# 拆分时只把「正片 / 剧场版 / OVA 等」当一季；纯 NC / PV / 菜单组不算一季
_SEASON_MAIN_KINDS = frozenset(
    {
        media.KIND_NORMAL,
        media.KIND_MOVIE,
        media.KIND_OVA,
        media.KIND_SP,
        media.KIND_MINI,
        media.KIND_REMIX,
        media.KIND_MUSIC,
        media.KIND_DRAMA,
    }
)

_CN_NUM_DIGITS = "零一二三四五六七八九"


def _cn_num_text(value: int) -> str:
    """1 → 一、12 → 十二、20 → 二十（季名用）。"""
    if value <= 0:
        return str(value)
    if value <= 10:
        return "十" if value == 10 else _CN_NUM_DIGITS[value]
    if value < 20:
        return "十" + _CN_NUM_DIGITS[value % 10]
    if value < 100:
        tens, ones = divmod(value, 10)
        return _CN_NUM_DIGITS[tens] + "十" + (_CN_NUM_DIGITS[ones] if ones else "")
    return str(value)


def _season_label_of(value: int) -> str:
    return f"第{_cn_num_text(value)}季"


def _is_extra_dir_name(name: str) -> bool:
    text = str(name or "")
    if not _SEASON_EXTRA_DIR.search(text):
        return False
    # 「K-ON_TV+Film+CD+...」这类合集包裹目录名字很长、带 TV / Film / Season，
    # 不能因为里面出现 CD 就当成附属目录跳过
    if re.search(r"(?i)(?:^|[^a-z])(?:tv|film|movies?|season|s\d{1,2})(?:[^a-z]|$)", text):
        return False
    return True


_SEASON_CN_RE = re.compile(r"第\s*([0-9一二三四五六七八九十两]+)\s*[季期部]")
_SEASON_EN_RE = re.compile(
    r"(?i)(?:season\s*0?(\d{1,2})"
    r"|(?<![\dA-Za-z])s0?(\d{1,2})(?!\d)"
    r"|(\d{1,2})(?:st|nd|rd|th)\s+season)"
)
_ROMAN_SEASON_RE = re.compile(r"(?i)(?<![A-Za-z0-9])(ii|iii|iv)(?![A-Za-z0-9])")
_ROMAN_NUMBERS = {"ii": 2, "iii": 3, "iv": 4}
_MOVIE_RE = re.compile(
    r"劇場版|剧场版|the\s+movie|(?<![A-Za-z])movies?(?![A-Za-z])|(?<![A-Za-z])films?(?![A-Za-z])",
    re.IGNORECASE,
)
_OVA_RE = re.compile(
    r"(?<![A-Za-z])(?:ova|oad)(?![A-Za-z])|特別篇|特别篇|番外篇?", re.IGNORECASE
)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)(?![xX])")


def _bucket_marker(leaf: str, series_title: str) -> tuple[str | None, int | None]:
    """看一季的目录名（或文件名）是什么：season / year / movie / ova / None。"""
    name = str(leaf or "")
    match = _SEASON_CN_RE.search(name)
    if match:
        value = media.cn_to_int(match.group(1))
        if value:
            return "season", value
    match = _SEASON_EN_RE.search(name)
    if match:
        raw = next((group for group in match.groups() if group), None)
        if raw is not None:
            value = int(raw)
            if 1 <= value <= 30:
                return "season", value
    match = _ROMAN_SEASON_RE.search(name)
    if match:
        return "season", _ROMAN_NUMBERS[match.group(1).lower()]
    if series_title:
        # 无职转生1 / [刀剑神域2]：系列名后紧跟 1–9
        match = re.search(
            re.escape(series_title) + r"\s*[\[\s]?\s*([1-9])(?!\d)", name
        )
        if match:
            return "season", int(match.group(1))
    if _MOVIE_RE.search(name):
        return "movie", None
    if _OVA_RE.search(name):
        return "ova", None
    years = [int(item) for item in _YEAR_RE.findall(name)]
    if years:
        return "year", years[0]
    return None, None


def _clean_bucket_title(leaf: str) -> str:
    """粗略去掉发布组 / 画质标签，用于判断哪一季是「本篇」。"""
    text = re.sub(r"\[[^\]]*\]", " ", str(leaf or ""))
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.split(
        r"(?i)\s*(?:\[|\b(?:BD|BDRip|WebRip|TV|Ma10p|1080p|720p|HEVC|AVC|x264|x265|FLAC|AAC|SPs?)\b)",
        text,
    )[0]
    return re.sub(r"[\s_.\-]+", " ", text).strip()


def _rel_under(rel: str, prefix: str) -> bool:
    return bool(prefix) and (rel == prefix or rel.startswith(prefix + "/"))


def _bucket_prefixes(video_rels: list[str]) -> list[str] | None:
    """找同一作品文件夹里的季度目录：按层往下分组，跳过纯附属目录。"""
    prefix = ""
    while True:
        prefix_parts = tuple(prefix.split("/")) if prefix else ()
        groups: dict[str, list[str]] = {}
        for rel in video_rels:
            parts = PurePosixPath(rel).parts
            if prefix_parts and parts[: len(prefix_parts)] != prefix_parts:
                continue
            rest = parts[len(prefix_parts) :]
            key = "" if len(rest) == 1 else rest[0]
            groups.setdefault(key, []).append(rel)
        non_extra = [
            key
            for key, rels in groups.items()
            if rels and not (key and _is_extra_dir_name(key))
        ]
        if len(non_extra) >= 2:
            prefixes: list[str] = []
            for key in non_extra:
                if key:
                    prefixes.append(f"{prefix}/{key}" if prefix else key)
                else:
                    prefixes.append(prefix)
            return prefixes
        if len(non_extra) == 1 and non_extra[0]:
            child = f"{prefix}/{non_extra[0]}" if prefix else non_extra[0]
            child_parts = PurePosixPath(child).parts
            child_groups: dict[str, list[str]] = {}
            for rel in video_rels:
                parts = PurePosixPath(rel).parts
                if parts[: len(child_parts)] != child_parts:
                    continue
                rest = parts[len(child_parts) :]
                key = "" if len(rest) == 1 else rest[0]
                child_groups.setdefault(key, []).append(rel)
            child_non_extra = [
                key
                for key, rels in child_groups.items()
                if rels and not (key and _is_extra_dir_name(key))
            ]
            # 只有外层是「合集包裹目录」且里面还分得出子目录时才继续往下
            if any(key for key in child_non_extra) or len(child_non_extra) >= 2:
                prefix = child
                continue
        return None


def _classify_buckets(
    entries: list[dict], series_title: str
) -> list[dict]:
    """给每个季度桶定顺序、季号与显示名（第一季 / 第二季 / 剧场版 / OVA / 2009）。"""
    max_normal = max(
        (int(item["kinds"].get(media.KIND_NORMAL, 0)) for item in entries), default=0
    )
    has_explicit_one = any(
        item["marker"] == "season" and item["value"] == 1 for item in entries
    )
    cleaned = [item["clean"] for item in entries if item["clean"]]
    for item in entries:
        marker, value = item["marker"], item["value"]
        if marker is None:
            normals = int(item["kinds"].get(media.KIND_NORMAL, 0))
            movies = int(item["kinds"].get(media.KIND_MOVIE, 0))
            if movies and not normals:
                item["kind"] = "movie"
            elif item.get("bucket_root") and not has_explicit_one:
                # 外层包裹目录本身放了本篇、下面另有剧场版 / OVA 子目录
                item["kind"] = "season"
                item["value"] = 1
            elif (
                item["clean"]
                and len(item["clean"]) >= 2
                and not has_explicit_one
                and any(
                    other != item["clean"]
                    and other.casefold().startswith(item["clean"].casefold())
                    for other in cleaned
                )
            ):
                # 「本篇」目录是其它续作目录名的前缀：例如 ...Sekai vs ...Sekai II
                item["kind"] = "season"
                item["value"] = 1
            elif normals <= 2 and max_normal >= 3:
                item["kind"] = "ova"
            else:
                item["kind"] = "season"
        else:
            item["kind"] = marker
        item["label"] = ""

    seasons = [item for item in entries if item["kind"] == "season"]
    years = [item for item in entries if item["kind"] == "year"]
    ovas = [item for item in entries if item["kind"] == "ova"]
    movies = [item for item in entries if item["kind"] == "movie"]

    explicit = sorted(
        (item for item in seasons if item["value"]),
        key=lambda item: (
            int(item["value"]),
            fs.natural_key(str(item["leaf"]).casefold()),
        ),
    )
    plain = sorted(
        (item for item in seasons if not item["value"]),
        key=lambda item: (
            0 if item.get("bucket_root") else 1,
            fs.natural_key(str(item["leaf"]).casefold()),
        ),
    )
    next_number = 1
    for item in explicit:
        number = int(item["value"])
        next_number = max(next_number, number + 1)
        item["label"] = _season_label_of(number)
    for item in plain:
        item["value"] = next_number
        item["label"] = _season_label_of(next_number)
        next_number += 1

    for item in sorted(years, key=lambda item: int(item["value"])):
        item["label"] = str(item["value"])

    ovas.sort(key=lambda item: fs.natural_key(str(item["leaf"]).casefold()))
    for index, item in enumerate(ovas):
        item["label"] = "OVA" if index == 0 else f"OVA {index + 1}"

    movies.sort(key=lambda item: fs.natural_key(str(item["leaf"]).casefold()))
    for index, item in enumerate(movies):
        item["label"] = "剧场版" if index == 0 else f"剧场版 {index + 1}"

    ordered = (
        sorted(
            seasons,
            key=lambda item: (
                int(item["value"] or 99),
                fs.natural_key(str(item["leaf"]).casefold()),
            ),
        )
        + sorted(years, key=lambda item: int(item["value"]))
        + ovas
        + movies
    )
    # 同名兜底编号，保证切换按钮文字不重复
    seen: dict[str, int] = {}
    for item in ordered:
        label = item["label"]
        seen[label] = seen.get(label, 0) + 1
        if seen[label] > 1:
            item["label"] = f"{label} {seen[label]}"
    return ordered


def _apply_split_fields(
    scan_work: dict,
    *,
    files: list[dict],
    empty_dirs: list[str],
    series_title: str,
    label: str,
    season_number: int | None,
    season_index: int,
) -> dict:
    base_id = str(scan_work.get("id") or "")
    title = series_title
    if label and label.casefold() not in series_title.casefold():
        title = f"{series_title} {label}"
    part = dict(scan_work)
    part["id"] = base_id if season_index == 1 else f"{base_id}#{label}"
    part["title"] = title
    part["folder"] = scan_work.get("folder") or scan_work.get("title") or series_title
    part["files"] = files
    part["empty_dirs"] = empty_dirs
    part["series_id"] = base_id
    part["series_title"] = series_title
    part["season"] = season_number
    part["season_label"] = label
    part["season_index"] = season_index
    return part


def _split_scan_work(scan_work: dict) -> list[dict]:
    """把扫描到的一个顶层文件夹按季拆成多部作品；拆不开就原样返回。"""
    files = list(scan_work.get("files") or [])
    empty_dirs = list(scan_work.get("empty_dirs") or [])
    series_title = str(scan_work.get("title") or scan_work.get("folder") or "").strip()
    video_rels = [
        str(item.get("rel") or "")
        for item in files
        if item.get("ext") in VIDEO_EXTS and item.get("rel")
    ]
    if len(video_rels) < 2:
        return [scan_work]
    base_path = Path(str(scan_work.get("path") or ""))
    rels_by_prefix: dict[str, list[str]] = {}

    prefixes = _bucket_prefixes(video_rels)
    if prefixes and len(prefixes) >= 2:
        entries: list[dict] = []
        for prefix in prefixes:
            if prefix:
                rels = [rel for rel in video_rels if _rel_under(rel, prefix)]
                leaf = PurePosixPath(prefix).name
            else:
                rels = [rel for rel in video_rels if len(PurePosixPath(rel).parts) == 1]
                leaf = series_title
            prefix_parts = PurePosixPath(prefix).parts if prefix else ()
            main_kinds: dict[str, int] = {}
            for rel in rels:
                under = PurePosixPath(rel).parts[len(prefix_parts) : -1]
                if any(_is_extra_dir_name(part) for part in under):
                    continue
                kind = media.parse(base_path / rel).kind
                main_kinds[kind] = main_kinds.get(kind, 0) + 1
            if not any(kind in _SEASON_MAIN_KINDS for kind in main_kinds):
                continue
            marker, value = _bucket_marker(leaf, series_title)
            entries.append(
                {
                    "prefix": prefix,
                    "leaf": leaf,
                    "marker": marker,
                    "value": value,
                    "kinds": main_kinds,
                    "clean": _clean_bucket_title(leaf),
                    "bucket_root": any(
                        other != prefix and _rel_under(other, prefix)
                        for other in prefixes
                    ),
                }
            )
        if len(entries) >= 2:
            ordered = _classify_buckets(entries, series_title)
            # 根部文件 / 顶层附属目录（特典、CD、torrent…）都归主季（第一项）
            main_prefix = ordered[0]["prefix"]
            buckets = [item["prefix"] for item in ordered]
            for item in files:
                rel = str(item.get("rel") or "")
                chosen = None
                best_len = -1
                for prefix in buckets:
                    if prefix and _rel_under(rel, prefix) and len(prefix) > best_len:
                        chosen = prefix
                        best_len = len(prefix)
                if chosen is None:
                    chosen = "" if "" in buckets else main_prefix
                rels_by_prefix.setdefault(chosen, []).append(rel)
            empty_by_prefix: dict[str, list[str]] = {}
            for rel in empty_dirs:
                chosen = None
                best_len = -1
                for prefix in buckets:
                    if prefix and _rel_under(rel, prefix) and len(prefix) > best_len:
                        chosen = prefix
                        best_len = len(prefix)
                if chosen is None:
                    chosen = "" if "" in buckets else main_prefix
                empty_by_prefix.setdefault(chosen, []).append(rel)
            parts: list[dict] = []
            for index, item in enumerate(ordered, 1):
                prefix = item["prefix"]
                wanted = set(rels_by_prefix.get(prefix, []))
                part_files = [
                    entry for entry in files if str(entry.get("rel") or "") in wanted
                ]
                season_number = (
                    int(item["value"]) if item["kind"] == "season" and item["value"] else None
                )
                parts.append(
                    _apply_split_fields(
                        scan_work,
                        files=part_files,
                        empty_dirs=empty_by_prefix.get(prefix, []),
                        series_title=series_title,
                        label=str(item["label"]),
                        season_number=season_number,
                        season_index=index,
                    )
                )
            return parts

    # 同一目录里平放着不同季的文件（S01E01 / S02E01、第1季 / 第2季…）：
    # 按文件名里的季号拆开，同名字幕 / 音轨跟着对应视频走。
    season_rels: dict[int, list[str]] = {}
    for rel in video_rels:
        path = PurePosixPath(rel)
        if any(_is_extra_dir_name(part) for part in path.parts[:-1]):
            continue
        season = media.parse(base_path / rel).season
        if not season:
            marker, value = _bucket_marker(path.stem, series_title)
            if marker == "season" and value:
                season = value
        if season:
            season_rels.setdefault(int(season), []).append(rel)
    if len(season_rels) < 2:
        return [scan_work]
    ordered_numbers = sorted(season_rels)
    main_season = ordered_numbers[0]
    rel_season: dict[str, int] = {}
    for season, rels in season_rels.items():
        for rel in rels:
            rel_season[rel] = season
    # 每个视频的 stem → 季号，供外挂字幕 / 同名音轨跟随
    stem_seasons = sorted(
        (
            (PurePosixPath(rel).stem.casefold(), season)
            for rel, season in rel_season.items()
        ),
        key=lambda item: -len(item[0]),
    )
    files_by_season: dict[int, list[dict]] = {number: [] for number in ordered_numbers}
    for entry in files:
        rel = str(entry.get("rel") or "")
        season = rel_season.get(rel)
        if season is None:
            stem = PurePosixPath(rel).stem.casefold()
            for video_stem, candidate in stem_seasons:
                if (
                    stem == video_stem
                    or stem.startswith(video_stem + ".")
                    or stem.startswith(video_stem + " ")
                ):
                    season = candidate
                    break
        if season is None:
            season = main_season
        files_by_season[season].append(entry)
    empty_by_season: dict[int, list[str]] = {number: [] for number in ordered_numbers}
    for rel in empty_dirs:
        empty_by_season[main_season].append(rel)
    parts = []
    for index, number in enumerate(ordered_numbers, 1):
        parts.append(
            _apply_split_fields(
                scan_work,
                files=files_by_season[number],
                empty_dirs=empty_by_season[number],
                series_title=series_title,
                label=_season_label_of(number),
                season_number=number,
                season_index=index,
            )
        )
    return parts


def series_works(library: dict | None, work: dict | None) -> list[dict]:
    """与 ``work`` 同属一个系列（同一个顶层文件夹拆出的多季）的全部作品，按季排序。

    不是拆分出来的季度作品、或系列里只剩一部时返回空列表，详情页据此决定
    要不要显示季度切换。
    """
    if not isinstance(work, dict) or not isinstance(library, dict):
        return []
    series_id = str(work.get("series_id") or "").strip()
    if not series_id:
        return []
    members: list[dict] = []
    for item in library.get("works") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("series_id") or "").strip() == series_id:
            members.append(item)
    if len(members) < 2:
        return []

    def _order(item: dict) -> tuple:
        try:
            index = int(item.get("season_index") or 0)
        except (TypeError, ValueError):
            index = 0
        return (
            index if index > 0 else 9999,
            fs.natural_key(str(item.get("title") or "").casefold()),
            str(item.get("id") or ""),
        )

    members.sort(key=_order)
    return members


def _file_signature(pairs) -> tuple[tuple[str, int], ...] | None:
    """把 (相对路径, 大小) 排成稳定的内容指纹，用来识别「文件夹改名」后的同一部作品。"""
    items: list[tuple[str, int]] = []
    for rel, size in pairs:
        text = str(rel or "").strip().replace("\\", "/")
        if not text:
            continue
        try:
            number = max(0, int(size or 0))
        except (TypeError, ValueError):
            number = 0
        items.append((text, number))
    if not items:
        return None
    return tuple(sorted(items))


def _scan_part_signature(part: dict) -> tuple[tuple[str, int], ...] | None:
    """扫描结果（拆分后的单部作品）里全部文件的 (rel, size) 指纹。"""
    if not isinstance(part, dict):
        return None
    files = part.get("files")
    if not isinstance(files, list) or not files:
        return None
    return _file_signature(
        (item.get("rel"), item.get("size"))
        for item in files
        if isinstance(item, dict) and item.get("rel")
    )


def _indexed_work_signature(work: dict) -> tuple[tuple[str, int], ...] | None:
    """旧索引里某部作品覆盖的全部文件 (rel, size) 指纹（从资源 / 字幕 / 附件还原）。"""
    if not isinstance(work, dict):
        return None
    pairs: list[tuple[object, object]] = []
    for resource in work.get("resources") or []:
        if not isinstance(resource, dict):
            continue
        kind = resource.get("kind")
        if kind == "cd":
            for track in resource.get("tracks") or []:
                if isinstance(track, dict) and track.get("rel"):
                    pairs.append((track.get("rel"), track.get("size")))
            continue
        if kind != "video":
            continue
        pairs.append((resource.get("rel"), resource.get("size")))
        for sub in resource.get("external_subtitles") or []:
            if isinstance(sub, dict) and sub.get("rel"):
                pairs.append((sub.get("rel"), sub.get("size")))
        for sidecar in resource.get("audio_sidecars") or []:
            if isinstance(sidecar, dict) and sidecar.get("rel"):
                pairs.append((sidecar.get("rel"), sidecar.get("size")))
    for accessory in work.get("accessories") or []:
        if isinstance(accessory, dict) and accessory.get("rel"):
            pairs.append((accessory.get("rel"), accessory.get("size")))
    return _file_signature(pairs)


def build(
    scan_result: dict,
    *,
    mode: str = "local",
    existing: dict | None = None,
    llm_cfg: llm.LlmConfig | None = None,
    log: LogFn = None,
) -> dict:
    """在扫描结果上构建索引字典（调用方决定是否落盘）。"""
    if mode not in ("local", "ai"):
        raise ValueError(f"不支持的构建方式：{mode}")
    if mode == "ai":
        if llm_cfg is None or not llm_cfg.ready:
            raise llm.LlmError("尚未配置 AI 服务，请先到「设置 → 在线 AI 服务」填写接口、模型与 API Key。")

    old_works = {}
    if isinstance(existing, dict):
        for item in existing.get("works", []):
            if isinstance(item, dict) and item.get("id"):
                old_works[item["id"]] = item

    works: list[dict] = []
    scan_works = scan_result.get("works", [])
    total = len(scan_works)
    # 先拆季并给每个条目找旧索引里的同 id 作品；找不到的再按「文件内容指纹」识别改名文件夹
    plans: list[list] = []
    for index, scan_work in enumerate(scan_works, 1):
        parts = _split_scan_work(scan_work)
        if len(parts) > 1:
            _log(
                log,
                f"[{index}/{total}] {scan_work.get('title', '')} 识别到 {len(parts)} 季/部，按季拆分",
            )
        for part in parts:
            _log(log, f"[{index}/{total}] 构建 {part.get('title', '')}")
            plans.append([part, old_works.get(part.get("id"))])

    natural_ids = {str(part.get("id") or "") for part, _old in plans}
    used_old_ids = {
        str(old.get("id") or "") for _part, old in plans if isinstance(old, dict)
    }
    pending = [entry for entry in plans if entry[1] is None]
    if pending and old_works:
        candidates_by_sig: dict[tuple[tuple[str, int], ...], list[dict]] = {}
        for old_id, old in old_works.items():
            if old_id in used_old_ids:
                continue
            sig = _indexed_work_signature(old)
            if sig:
                candidates_by_sig.setdefault(sig, []).append(old)
        for entry in pending:
            part = entry[0]
            sig = _scan_part_signature(part)
            if not sig:
                continue
            candidates = [
                old
                for old in candidates_by_sig.get(sig, [])
                if old.get("category") == part.get("category")
                and str(old.get("id") or "") not in used_old_ids
                and str(old.get("id") or "") not in natural_ids
            ]
            if len(candidates) != 1:
                continue
            old = candidates[0]
            old_id = str(old.get("id") or "")
            used_old_ids.add(old_id)
            # 文件夹改名后沿用旧作品 id：元数据绑定、观看历史、播放进度都还能接上
            part["id"] = old_id
            if part.get("series_id"):
                part["series_id"] = str(old.get("series_id") or old_id)
            entry[1] = old

    for part, old_work in plans:
        works.append(_build_work(part, old_work))

    cat_order = {CATEGORY_TV: 0, CATEGORY_MOVIE: 1}
    works.sort(
        key=lambda work: (
            cat_order.get(work.get("category"), 9),
            fs.natural_key(
                str(work.get("series_title") or work.get("title", "")).casefold()
            ),
            int(work.get("season_index") or 0),
            fs.natural_key(str(work.get("title", "")).casefold()),
        )
    )

    warnings = list(scan_result.get("problems", []))
    if mode == "ai":
        _ai_enrich(works, llm_cfg, log=log, warnings=warnings)

    library = {
        "version": INDEX_VERSION,
        "built_at": _iso_now(),
        "build_mode": mode,
        "roots": dict(scan_result.get("roots", {})),
        "warnings": warnings,
        "works": works,
    }
    library["stats"] = _index_stats(library)
    return library


# ------------------------------------------------------------------ 作品动作（播放 / 搜字幕 / 单部刷新）


def work_video_resources(work: dict) -> list[dict]:
    """作品里的视频资源（保持索引内的排序）。"""
    if not isinstance(work, dict):
        return []
    return [
        resource
        for resource in work.get("resources") or []
        if isinstance(resource, dict)
        and resource.get("kind") == "video"
        and resource.get("rel")
    ]


def work_video_paths(work: dict, *, existing_only: bool = True) -> list[Path]:
    """作品的视频绝对路径；``existing_only`` 时只留磁盘上确实存在的文件。"""
    raw_root = str(work.get("path") or "").strip() if isinstance(work, dict) else ""
    if not raw_root:
        return []
    root = Path(raw_root)
    paths: list[Path] = []
    for resource in work_video_resources(work):
        path = root / str(resource.get("rel") or "")
        if existing_only:
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
        paths.append(path)
    return paths


def _work_video_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _episode_play_label(resource: dict) -> str:
    vtype = str(resource.get("type") or "")
    if vtype == TYPE_MOVIE:
        return "剧场版"
    episode = resource.get("episode")
    if episode is not None:
        try:
            number = int(episode)
        except (TypeError, ValueError):
            number = None
        if number is not None:
            season = resource.get("season")
            if season is not None:
                try:
                    return f"S{int(season):02d}E{number:02d}"
                except (TypeError, ValueError):
                    pass
            return f"第{number:02d}话"
    label = str(resource.get("label") or "").strip()
    return label or str(resource.get("name") or "正片")


def work_episodes(work: dict) -> list[dict]:
    """给播放页用的集数列表：按索引顺序返回存在的正片 / 剧场版。

    每项 ``{"path", "rel", "label", "name", "episode", "season", "type"}``：
    ``label`` 是界面显示的集号（如「第01话」「S01E01」「剧场版」），重名时补序号；
    作品没有正片 / 剧场版时退回全部视频（例如纯 OVA 作品）。跳过磁盘上不存在的文件。
    """
    if not isinstance(work, dict):
        return []
    raw_root = str(work.get("path") or "").strip()
    if not raw_root:
        return []
    root = Path(raw_root)
    videos = work_video_resources(work)
    main = [
        resource
        for resource in videos
        if resource.get("type") in (TYPE_EPISODE, TYPE_MOVIE)
    ]
    chosen = main or videos
    episodes: list[dict] = []
    seen: dict[str, int] = {}
    for resource in chosen:
        rel = str(resource.get("rel") or "")
        if not rel:
            continue
        path = root / rel
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        label = _episode_play_label(resource)
        count = seen.get(label, 0) + 1
        seen[label] = count
        if count > 1:
            label = f"{label} {count}"
        episodes.append(
            {
                "path": str(path),
                "rel": rel,
                "label": label,
                "name": str(resource.get("name") or path.name),
                "episode": resource.get("episode"),
                "season": resource.get("season"),
                "type": resource.get("type"),
            }
        )
    return episodes


def _work_video_allowed(work: dict) -> set[str]:
    """作品自己的视频绝对路径集合（拆分后的季度作品只认自己那一季的文件）。"""
    raw_root = str(work.get("path") or "").strip() if isinstance(work, dict) else ""
    if not raw_root:
        return set()
    root = Path(raw_root)
    return {
        _work_video_key(root / str(resource.get("rel") or ""))
        for resource in work_video_resources(work)
    }


def _scan_video_groups(
    root: Path, allowed: set[str] | None = None
) -> list[subcheck.EpisodeGroup]:
    """按「MKV剧集字幕检查」的方式给作品目录的视频分组，只留正片 / 剧场版主组。

    纯 NCOP / NCED / SP / 特典组、以及标着 Bonus / SPs / CMs / Live / 原画 等
    附属内容的目录都会排除；``allowed`` 给出时只看这些视频（多季拆分后每个
    季度作品只筛自己那一季的文件）。扫描失败时返回空列表。
    """
    try:
        report = subcheck.scan(
            root,
            recursive=True,
            video_exts=VIDEO_EXTS,
            check_embedded=False,
            check_external=False,
        )
    except OSError:
        return []
    groups: list[subcheck.EpisodeGroup] = []
    for group in report.groups:
        if not group.episodes:
            continue
        if _group_is_extra(group):
            continue
        entries = (
            group.episodes
            if allowed is None
            else [
                entry
                for entry in group.episodes
                if _work_video_key(entry.video) in allowed
            ]
        )
        if not entries:
            continue
        if any(
            entry.parsed.kind in (media.KIND_NORMAL, media.KIND_MOVIE)
            for entry in entries
        ):
            groups.append(
                subcheck.EpisodeGroup(group.title, group.parent, entries)
            )
    return groups


# 组标题 / 所在目录名里带这些词，说明是续作 / 剧场版 / 外传，不是正传
_CONTINUATION_TITLE = re.compile(
    r"(?:^|[\s._\-\[(（])(?:0|2|3|4|ii|iii|iv|s0?[2-9]|s1\d|season\s*[2-9]|"
    r"第[二三四五六七八九十\d]季|续|续作|外传|番外|剧场版|劇場版|movie|film|ova|ona|"
    r"特别篇|hen|part\s*\d+|篇)(?=$|[\s._\-\])）])",
    re.IGNORECASE,
)

# 附属内容（花絮 / 特典 / 广告 / 演唱会等），不参与正传目标与搜字幕范围
_EXTRA_TITLE = re.compile(
    r"(?:^|[\s._\-\[(（])(?:sp|sps|special|specials|bonus|extras?|cm|cms|nc|ncop|nced|"
    r"op|ed|pv|previews?|menu|menus|live|events?|music|ost|scan|artbook|cd)"
    r"(?=$|[\s._\-\])）])"
    r"|特典|映像|预告|花絮|访谈|原画|设定|广告|番宣|台词本?|台本|分镜|絵コンテ",
    re.IGNORECASE,
)


def _group_label(group: subcheck.EpisodeGroup) -> str:
    return str(group.title or "").strip() or str(group.parent.name or "")


def _group_is_extra(group: subcheck.EpisodeGroup) -> bool:
    """组名或所在目录是 Bonus / SPs / CMs / Live / 特典 / 原画 等附属内容。"""
    for text in (_group_label(group), str(group.parent.name or "")):
        if _EXTRA_TITLE.search(text):
            return True
    return False


def _group_is_continuation(group: subcheck.EpisodeGroup) -> bool:
    return bool(_CONTINUATION_TITLE.search(_group_label(group)))


# 组名里的年份：同一系列多年份并存时，较早的那一部算正传
_YEAR_TAG = re.compile(r"(?:^|\D)((?:19|20)\d{2})(?:\D|$)")


def _group_year(group: subcheck.EpisodeGroup) -> int:
    found = _YEAR_TAG.search(_group_label(group))
    return int(found.group(1)) if found else 0


def _rank_video_groups(
    groups: list[subcheck.EpisodeGroup],
) -> list[subcheck.EpisodeGroup]:
    """正传组排前面：含正片集的优先，再看续作 / 剧场版标记、年份、集数与名字。"""
    return sorted(
        groups,
        key=lambda group: (
            0
            if any(entry.parsed.kind == media.KIND_NORMAL for entry in group.episodes)
            else 1,
            1 if _group_is_continuation(group) else 0,
            _group_year(group) or 9999,
            -len(group.episodes),
            len(_group_label(group)),
            str(group.parent),
            group.title,
        ),
    )


def play_target(work: dict) -> Path | None:
    """「立即播放」的目标视频：优先正片 / 剧场版，没有时退回其它存在的视频。

    同一作品目录里分开放着多季 / 续作 / 剧场版时（如 ``Steins;Gate S1/`` 与
    ``Steins;Gate 0/``），只在本作品自己的视频里按「正传优先」挑组，不让
    续作或别的季度抢走播放目标。
    """
    videos = work_video_resources(work)
    if not videos:
        return None
    raw_root = str(work.get("path") or "").strip()
    if not raw_root:
        return None
    root = Path(raw_root)
    parents = {
        str(Path(str(resource.get("rel") or "")).parent) for resource in videos
    }
    if len(parents) > 1:
        groups = _scan_video_groups(root, _work_video_allowed(work))
        if len(groups) > 1:
            for group in _rank_video_groups(groups):
                for entry in group.episodes:
                    try:
                        if entry.video.is_file():
                            return entry.video
                    except OSError:
                        continue
    main = [
        resource
        for resource in videos
        if resource.get("type") in (TYPE_EPISODE, TYPE_MOVIE)
    ]
    ordered = main + [resource for resource in videos if resource not in main]
    for resource in ordered:
        path = root / str(resource.get("rel") or "")
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def subtitle_search_scope(work: dict) -> tuple[str, list[Path]]:
    """在线搜字幕的范围：(关键词, 视频列表)。

    分组方式与「MKV剧集字幕检查」一致：同一作品目录下按「解析标题 + 父目录」分组，
    但只看这部作品自己的视频——多季拆分后的每一季只搜自己那一季，不会把续作
    或别的季度混进范围；纯 NCOP / NCED / SP / 特典组不纳入。包含主视频
    （``play_target``）的组排最前，提交给 AI 的视频列表带相对目录名。

    关键词优先用系列名（拆分后的季度作品用系列名搜，召回更全，由 AI 按季
    判断配对），其次 AI 中文标题 → Bangumi 中文名 → 文件夹名 → 原名，都没有
    时才退回组内文件名解析出的标题，再过一遍 ``subsearch.clean_query``。
    """
    if not isinstance(work, dict):
        return "", []
    raw_root = str(work.get("path") or "").strip()
    if not raw_root:
        return "", []
    root = Path(raw_root)
    try:
        if not root.is_dir():
            return "", []
    except OSError:
        return "", []
    groups = _scan_video_groups(root, _work_video_allowed(work))
    if not groups:
        return "", []
    target = play_target(work)
    target_key = str(target).casefold() if target is not None else ""

    def has_target(group: subcheck.EpisodeGroup) -> bool:
        return bool(target_key) and any(
            str(entry.video).casefold() == target_key for entry in group.episodes
        )

    groups = sorted(
        groups,
        key=lambda group: (
            0 if has_target(group) else 1,
            1 if _group_is_continuation(group) else 0,
            -len(group.episodes),
            str(group.parent),
        ),
    )
    videos: list[Path] = []
    seen: set[str] = set()
    for group in groups:
        for entry in group.episodes:
            key = str(entry.video).casefold()
            if key in seen:
                continue
            try:
                if not entry.video.is_file():
                    continue
            except OSError:
                continue
            seen.add(key)
            videos.append(entry.video)
    if not videos:
        return "", []
    ai = work.get("ai") if isinstance(work.get("ai"), dict) else {}
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    title = ""
    for value in (
        work.get("series_title"),
        ai.get("title_zh"),
        meta.get("name_cn"),
        work.get("title"),
        meta.get("name"),
        ai.get("title_ja"),
        ai.get("title_romaji"),
        ai.get("title_en"),
    ):
        text = str(value or "").strip()
        if not text:
            continue
        cleaned = subsearch.clean_query(text)
        if cleaned:
            title = cleaned
            break
    if not title:
        entry = groups[0].episodes[0]
        raw_title = str(entry.parsed.title or "").strip() or groups[0].title
        title = subsearch.clean_query(raw_title)
    return title, videos


def refresh_work(library: dict, work_id: str, *, log: LogFn = None) -> dict | None:
    """重新扫描并构建索引里的某一部作品。

    在线补齐字幕等只改动作品目录的操作之后调用：只重扫这一部作品的文件夹，
    更新资源清单 / 外挂字幕 / 统计并写回 ``library``（不落盘，由调用方保存）。
    保留已有元数据、AI 标题，以及 AI 纠正过的资源类型；作品或目录不存在时返回 None。
    """
    if not isinstance(library, dict):
        return None
    works = library.get("works")
    if not isinstance(works, list):
        return None
    position = None
    old_work: dict | None = None
    for index, item in enumerate(works):
        if isinstance(item, dict) and str(item.get("id") or "") == str(work_id):
            position = index
            old_work = item
            break
    if position is None or old_work is None:
        return None
    raw_root = str(old_work.get("path") or "").strip()
    if not raw_root:
        return None
    root = Path(raw_root)
    try:
        if not root.is_dir():
            return None
    except OSError:
        return None
    category = (
        old_work.get("category")
        if old_work.get("category") in CATEGORY_KEYS
        else CATEGORY_TV
    )
    _log(log, f"刷新作品：{old_work.get('title', '')}")
    scan_work = _scan_work(root, category)
    if old_work.get("series_id"):
        # 多季作品：整目录重扫后再拆一次，只取回当前这一季（按 id 对应）
        current_id = str(old_work.get("id") or "")
        split = [
            part
            for part in _split_scan_work(scan_work)
            if str(part.get("id") or "") == current_id
        ]
        if not split:
            return None
        scan_work = split[0]
    else:
        scan_work["id"] = str(old_work.get("id") or scan_work["id"])
    new_work = _build_work(scan_work, old_work)
    if isinstance(old_work.get("ai"), dict):
        new_work["ai"] = copy.deepcopy(old_work["ai"])
    old_videos = {
        str(resource.get("rel")): resource
        for resource in old_work.get("resources") or []
        if isinstance(resource, dict) and resource.get("kind") == "video"
    }
    for resource in new_work.get("resources", []):
        prev = old_videos.get(str(resource.get("rel")))
        if (
            prev is not None
            and prev.get("type_source") == "ai"
            and prev.get("type") in _AI_ALLOWED_TYPES
        ):
            vtype = prev["type"]
            resource["type"] = vtype
            resource["type_label"] = TYPE_LABELS.get(vtype, vtype)
            resource["type_source"] = "ai"
            resource["label"] = _label_for(
                vtype, resource.get("episode"), resource.get("season")
            )
    _refresh_work_stats(new_work)
    works[position] = new_work
    library["stats"] = _index_stats(library)
    return new_work


# ------------------------------------------------------------------ AI 构建

_AI_SYSTEM_PROMPT = """你是动漫媒体库整理助手。下面是一批作品（每个条目是一部作品；多季番剧已按季拆成多个条目，每个条目只代表其中一季 / 一部，title 已带季名，series_title 与 season_label 会给出所属系列和季名），请完成两件事：
1. 根据条目给的标题、系列名、季名、分类和样例文件名，推断「这个条目自己」的规范标题并给出中文标题、日文原名、罗马音、英文名（不知道的字段留空字符串，不要编造）。不同季度要按各自那一季的标题填写，不要把第一季的标题套给第二季。
2. 只对列在 unknown_videos 里的视频资源判断它实际属于哪种资源类型；判不准就保持 unknown_video。

资源类型只能取：episode（正片）、movie（剧场版）、ova（OVA/OAD）、sp（SP/特典）、nc（NCOP/NCED 无字幕片头片尾）、pv（预告/PV）、cm（广告/CM）、menu（菜单）、mini（迷你动画）、remix（Remix）、music（音乐影像/主题歌）、iv（采访）、drama（广播剧）、unknown_video（未知）。
建议：空目录的 chapter_hints 常是集号对应篇章名；menu/PV/SP 等特典不要判成正片。

只输出 JSON，不要 markdown 代码块，格式：
{"works":[{"index":1,"title_zh":"","title_ja":"","title_romaji":"","title_en":"","overrides":[{"rel":"原样照抄给出的相对路径","type":"episode"}],"notes":""}]}
index 对应下面列表的序号；overrides 只在有把握时给出，rel 必须与输入完全一致。"""

_AI_BATCH_SIZE = 10


def _ai_batch_payload(batch: list[dict]) -> list[dict]:
    items = []
    for index, work in enumerate(batch, 1):
        videos = [r for r in work.get("resources", []) if r.get("kind") == "video"]
        unknown = [
            {"rel": r["rel"], "name": r["name"], "current_type": r["type"]}
            for r in videos
            if r.get("type") == TYPE_UNKNOWN
        ]
        item = {
            "index": index,
            "title": work.get("title", ""),
            "category": work.get("category_label", ""),
            "unknown_videos": unknown,
            "sample_names": [r["name"] for r in videos[:3]],
        }
        if work.get("series_title"):
            item["series_title"] = str(work.get("series_title") or "")
            item["season_label"] = str(work.get("season_label") or "")
        hints = work.get("chapter_hints") or []
        if hints:
            item["chapter_hints"] = [h.get("name", "") for h in hints[:12]]
        items.append(item)
    return items


def _apply_ai_item(work: dict, item: dict) -> bool:
    changed = False
    titles = {}
    for key in ("title_zh", "title_ja", "title_romaji", "title_en"):
        value = item.get(key)
        titles[key] = value.strip() if isinstance(value, str) else ""
    notes = item.get("notes")
    notes = notes.strip() if isinstance(notes, str) else ""

    resources = {r.get("rel"): r for r in work.get("resources", []) if r.get("kind") == "video"}
    applied = 0
    for override in item.get("overrides") or []:
        if not isinstance(override, dict):
            continue
        rel = override.get("rel")
        vtype = override.get("type")
        if not isinstance(rel, str) or vtype not in _AI_ALLOWED_TYPES:
            continue
        resource = resources.get(rel)
        if resource is None:
            continue
        resource["type"] = vtype
        resource["type_label"] = TYPE_LABELS.get(vtype, vtype)
        resource["type_source"] = "ai"
        resource["label"] = _label_for(vtype, resource.get("episode"), resource.get("season"))
        applied += 1
        changed = True
    if any(titles.values()) or notes or applied:
        work["ai"] = {
            **titles,
            "notes": notes,
            "model": item.get("_model", ""),
        }
        changed = True
    return changed


def _ai_enrich(
    works: list[dict],
    cfg: llm.LlmConfig,
    *,
    log: LogFn = None,
    warnings: list[str] | None = None,
) -> None:
    if not works:
        return
    for start in range(0, len(works), _AI_BATCH_SIZE):
        batch = works[start : start + _AI_BATCH_SIZE]
        _log(log, f"AI 整理作品 {start + 1}-{start + len(batch)}/{len(works)} …")
        payload_items = _ai_batch_payload(batch)
        user_prompt = json.dumps({"works": payload_items}, ensure_ascii=False, indent=1)
        try:
            data, cached = llm.request_json(
                cfg,
                _AI_SYSTEM_PROMPT,
                user_prompt,
                namespace="library-ai-v2",
                use_cache=True,
            )
        except llm.LlmError as exc:
            message = f"AI 批次 {start // _AI_BATCH_SIZE + 1} 失败：{exc}"
            if warnings is not None:
                warnings.append(message)
            _log(log, message)
            continue
        items = data.get("works") if isinstance(data, dict) else None
        if not isinstance(items, list):
            message = f"AI 批次 {start // _AI_BATCH_SIZE + 1} 返回结构不对（缺少 works 列表）"
            if warnings is not None:
                warnings.append(message)
            _log(log, message)
            continue
        touched: set[int] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index")) - 1
            except (TypeError, ValueError):
                continue
            if not (0 <= index < len(batch)) or index in touched:
                continue
            item = dict(item)
            item["_model"] = cfg.model
            if _apply_ai_item(batch[index], item):
                touched.add(index)
        for work in batch:
            _refresh_work_stats(work)


# ------------------------------------------------------------------ 统计与搜索


def _index_stats(library: dict) -> dict:
    works = library.get("works", [])
    by_category = {
        cat: {"works": 0, "episodes": 0, "movies": 0, "resources": 0, "size": 0}
        for cat in CATEGORY_KEYS
    }
    resources = episodes = movies = cds = accessories = 0
    total_size = 0
    metadata_matched = metadata_manual = 0
    for work in works:
        cat = work.get("category", CATEGORY_TV)
        stats = work.get("stats") or {}
        bucket = by_category.setdefault(
            cat, {"works": 0, "episodes": 0, "movies": 0, "resources": 0, "size": 0}
        )
        bucket["works"] += 1
        bucket["episodes"] += int(stats.get("episode_count", 0))
        bucket["movies"] += int(stats.get("movie_count", 0))
        bucket["resources"] += int(stats.get("resource_count", 0))
        bucket["size"] += int(stats.get("total_size", 0))
        resources += int(stats.get("resource_count", 0))
        episodes += int(stats.get("episode_count", 0))
        movies += int(stats.get("movie_count", 0))
        cds += int(stats.get("cd_album_count", 0))
        accessories += int(stats.get("accessory_count", 0))
        total_size += int(stats.get("total_size", 0))
        meta = work.get("metadata")
        if isinstance(meta, dict):
            metadata_matched += 1
            if meta.get("manual"):
                metadata_manual += 1
    return {
        "works": len(works),
        "resources": resources,
        "episodes": episodes,
        "movies": movies,
        "cd_albums": cds,
        "accessories": accessories,
        "total_size": total_size,
        "metadata_matched": metadata_matched,
        "metadata_manual": metadata_manual,
        "by_category": by_category,
    }


def library_stats(library: dict | None) -> dict:
    if not isinstance(library, dict):
        return _index_stats({"works": []})
    if isinstance(library.get("stats"), dict):
        return library["stats"]
    return _index_stats(library)


def work_haystack(work: dict) -> str:
    """把作品里可被搜索的文字拼成一串（全部小写）。"""
    chunks: list[str] = [
        str(work.get("title", "")),
        str(work.get("series_title", "")),
        str(work.get("season_label", "")),
        str(work.get("folder", "")),
        str(work.get("category_label", "")),
    ]
    ai = work.get("ai") or {}
    if isinstance(ai, dict):
        for key in ("title_zh", "title_ja", "title_romaji", "title_en", "notes"):
            if ai.get(key):
                chunks.append(str(ai[key]))
    meta = work.get("metadata")
    if isinstance(meta, dict):
        for key in ("name", "name_cn", "summary", "date"):
            if meta.get(key):
                chunks.append(str(meta[key]))
        for tag in meta.get("tags") or []:
            if isinstance(tag, str):
                chunks.append(tag)
            elif isinstance(tag, dict) and tag.get("name"):
                chunks.append(str(tag["name"]))
        for alias in meta.get("aliases") or []:
            chunks.append(str(alias))
    for hint in work.get("chapter_hints") or []:
        chunks.append(str(hint.get("name", "")))
    for resource in work.get("resources") or []:
        chunks.append(str(resource.get("rel", "")))
        chunks.append(str(resource.get("type_label", "")))
        chunks.append(str(resource.get("label", "")))
        chunks.append(str(resource.get("group", "")))
        for sub in resource.get("external_subtitles") or []:
            chunks.append(str(sub.get("name", "")))
        for track in resource.get("tracks") or []:
            chunks.append(str(track.get("name", "")))
    for accessory in work.get("accessories") or []:
        chunks.append(str(accessory.get("rel", "")))
        chunks.append(str(accessory.get("type_label", "")))
    return "\n".join(chunks).casefold()


def _search_rank(work: dict, query: str) -> int:
    tokens = [token for token in query.casefold().split() if token]
    if not tokens:
        return 0
    title = str(work.get("title", "")).casefold()
    if all(token in title for token in tokens):
        return 0 if title == query.strip().casefold() else 1
    meta = work.get("metadata") or {}
    names = []
    if isinstance(meta, dict):
        names = [str(meta.get("name_cn") or ""), str(meta.get("name") or "")]
        names += [str(alias) for alias in meta.get("aliases") or []]
    ai = work.get("ai") or {}
    if isinstance(ai, dict):
        names += [str(ai.get(k) or "") for k in ("title_zh", "title_ja", "title_romaji", "title_en")]
    for name in names:
        if name and all(token in name.casefold() for token in tokens):
            return 2
    return 3


def search_works(
    library: dict | None,
    query: str = "",
    *,
    category: str = "all",
) -> list[dict]:
    """在索引里搜作品：空格分隔的多个词要同时命中（标题 / 元数据 / 文件名 / 字幕组等）。"""
    if not isinstance(library, dict):
        return []
    query = (query or "").strip()
    tokens = [token for token in query.casefold().split() if token]
    works = library.get("works", [])
    selected: list[tuple[int, int, dict]] = []
    for order, work in enumerate(works):
        if category in CATEGORY_KEYS and work.get("category") != category:
            continue
        if tokens:
            haystack = work_haystack(work)
            if not all(token in haystack for token in tokens):
                continue
            rank = _search_rank(work, query)
        else:
            rank = 0
        selected.append((rank, order, work))
    selected.sort(key=lambda item: (item[0], item[1]))
    return [work for _, _, work in selected]


# ------------------------------------------------------------------ 在线元数据（Bangumi）

BANGUMI_API = "https://api.bgm.tv"
_USER_AGENT = f"mx_anime_tool/{__version__} (personal anime library manager)"
_METADATA_MIN_SCORE = 0.55
_METADATA_STRONG_SCORE = 0.78


def _http_json(url: str, *, data: dict | None = None, timeout: int = 20) -> dict | list:
    body = None
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "application/json",
    }
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
            detail = payload.get("description") or payload.get("title") or ""
        except Exception:  # noqa: BLE001 - 错误体解析失败不掩盖原始错误
            pass
        hint = {404: "条目不存在", 429: "请求过于频繁"}.get(exc.code, f"HTTP {exc.code}")
        raise MetadataError(f"{hint}：{detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise MetadataError(f"网络不可达：{exc.reason}") from exc
    except TimeoutError as exc:
        raise MetadataError(f"请求超时（{timeout}s）") from exc
    except ValueError as exc:
        raise MetadataError(f"返回内容不是合法 JSON：{exc}") from exc


def bangumi_search(keyword: str, *, limit: int = 6, timeout: int = 20) -> list[dict]:
    """按关键词搜索 Bangumi 动画条目，返回原始结果列表。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    url = f"{BANGUMI_API}/v0/search/subjects?limit={max(1, min(20, limit))}"
    payload = {"keyword": keyword, "filter": {"type": [2]}}
    data = _http_json(url, data=payload, timeout=timeout)
    items = data.get("data") if isinstance(data, dict) else None
    return [item for item in items or [] if isinstance(item, dict)]


def bangumi_subject(subject_id: int, *, timeout: int = 20) -> dict:
    """读取 Bangumi 条目详情。"""
    data = _http_json(f"{BANGUMI_API}/v0/subjects/{int(subject_id)}", timeout=timeout)
    if not isinstance(data, dict) or not data.get("id"):
        raise MetadataError("条目详情为空")
    return data


def _aliases_from_infobox(infobox: object) -> list[str]:
    aliases: list[str] = []
    if not isinstance(infobox, list):
        return aliases
    wanted = ("别名", "中文名", "日文名", "英文名", "罗马字", "罗马音", "简称")
    for entry in infobox:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key", ""))
        if not any(word in key for word in wanted):
            continue
        value = entry.get("value")
        if isinstance(value, str):
            candidates = re.split(r"[/／、,，;；\n]", value)
        elif isinstance(value, list):
            candidates = []
            for piece in value:
                if isinstance(piece, dict):
                    candidates.append(str(piece.get("v", "")))
                elif isinstance(piece, str):
                    candidates.append(piece)
        else:
            continue
        for candidate in candidates:
            text = candidate.strip()
            if text and text not in aliases:
                aliases.append(text)
    return aliases


def _metadata_from_subject(subject: dict) -> dict:
    images = subject.get("images") or {}
    cover = ""
    if isinstance(images, dict):
        cover = images.get("large") or images.get("common") or images.get("medium") or images.get("small") or ""
    rating = subject.get("rating") or {}
    score = rating.get("score") if isinstance(rating, dict) else None
    rank = rating.get("rank") if isinstance(rating, dict) else None
    tags: list[str] = []
    for tag in subject.get("tags") or []:
        if isinstance(tag, dict) and tag.get("name"):
            tags.append(str(tag["name"]))
        elif isinstance(tag, str):
            tags.append(tag)
        if len(tags) >= 12:
            break
    aliases = _aliases_from_infobox(subject.get("infobox"))
    name_cn = str(subject.get("name_cn") or "").strip()
    name = str(subject.get("name") or "").strip()
    for candidate in (name_cn, name):
        if candidate and candidate not in aliases:
            aliases.append(candidate)
    try:
        subject_id = int(subject.get("id"))
    except (TypeError, ValueError):
        subject_id = 0
    return {
        "source": "bangumi",
        "id": subject_id,
        "name": name,
        "name_cn": name_cn,
        "aliases": aliases,
        "summary": str(subject.get("summary") or "").strip(),
        "date": str(subject.get("date") or "").strip(),
        "eps": subject.get("eps") or subject.get("total_episodes") or None,
        "score": score,
        "rank": rank,
        "tags": tags,
        "cover": cover,
        "cover_file": "",
        "url": f"https://bgm.tv/subject/{subject_id}" if subject_id else "",
        "fetched_at": _iso_now(),
        "manual": False,
    }


def _title_score(query: str, subject: dict) -> float:
    q = _norm_title(query)
    if not q:
        return 0.0
    names = [subject.get("name"), subject.get("name_cn")]
    infobox = subject.get("infobox")
    if isinstance(infobox, list):
        names.extend(_aliases_from_infobox(infobox))
    best = 0.0
    for name in names:
        r = _norm_title(str(name or ""))
        if not r:
            continue
        if q == r:
            score = 1.0
        elif q.startswith(r) or r.startswith(q):
            score = 0.86 + 0.08 * (min(len(q), len(r)) / max(len(q), len(r)))
        elif r in q or q in r:
            score = 0.78 + 0.06 * (min(len(q), len(r)) / max(len(q), len(r)))
        else:
            score = difflib.SequenceMatcher(None, q, r).ratio() * 0.9
        best = max(best, score)
    return best


def _download_cover(url: str, covers_dir: Path, subject_id: int, *, timeout: int = 20) -> str:
    """下载封面到 covers/，返回相对索引文件的路径；失败返回空字符串。"""
    if not url:
        return ""
    suffix = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    name = f"{subject_id}{suffix}"
    covers_dir.mkdir(parents=True, exist_ok=True)
    target = covers_dir / name
    if target.is_file() and target.stat().st_size > 0:
        return f"{COVERS_DIR_NAME}/{name}"
    headers = {"User-Agent": _USER_AGENT, "Referer": "https://bgm.tv/"}
    blob = b""
    for attempt in range(2):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                blob = response.read()
        except (OSError, urllib.error.URLError, TimeoutError):
            blob = b""
        if blob:
            break
        if attempt == 0:
            time.sleep(0.5)
    if not blob:
        return ""
    try:
        temp = target.with_name(name + ".tmp")
        temp.write_bytes(blob)
        os.replace(temp, target)
    except OSError:
        return ""
    return f"{COVERS_DIR_NAME}/{name}"


def _metadata_queries(work: dict) -> list[str]:
    ai = work.get("ai") or {}
    candidates: list[str] = []
    if isinstance(ai, dict):
        for key in ("title_zh", "title_ja", "title_romaji", "title_en"):
            value = str(ai.get(key) or "").strip()
            if value:
                candidates.append(value)
    candidates.append(str(work.get("title") or "").strip())
    result: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result[:3]


def _match_metadata(work: dict, *, timeout: int = 20) -> dict | None:
    """用作品标题（含 AI 给出的别名）去 Bangumi 找最匹配的条目。"""
    best: tuple[float, dict] | None = None
    for query in _metadata_queries(work):
        results = bangumi_search(query, limit=5, timeout=timeout)
        for item in results:
            score = _title_score(query, item)
            if best is None or score > best[0]:
                best = (score, item)
        if best is not None and best[0] >= _METADATA_STRONG_SCORE:
            break
    if best is None or best[0] < _METADATA_MIN_SCORE:
        return None
    return best[1]


def _fetch_and_store(
    work: dict,
    subject: dict,
    *,
    index_file: str | os.PathLike[str] | None,
    timeout: int = 20,
    fetch_detail: bool = True,
) -> dict:
    subject_id = subject.get("id")
    detail = subject
    if fetch_detail:
        try:
            detail = bangumi_subject(int(subject_id), timeout=timeout)
        except (MetadataError, TypeError, ValueError):
            detail = subject
    metadata = _metadata_from_subject(detail)
    if not metadata.get("id") and subject_id:
        metadata["id"] = int(subject_id)
        metadata["url"] = f"https://bgm.tv/subject/{int(subject_id)}"
    covers = covers_dir_for(index_file)
    relative = _download_cover(metadata.get("cover", ""), covers, metadata["id"], timeout=timeout)
    metadata["cover_file"] = relative
    work["metadata"] = metadata
    return metadata


def fetch_metadata(
    library: dict,
    *,
    index_file: str | os.PathLike[str] | None = None,
    only_missing: bool = True,
    timeout: int = 20,
    log: LogFn = None,
) -> dict:
    """逐个作品拉取 Bangumi 元数据（写回 library["works"] 的 metadata 字段）。"""
    works = library.get("works", []) if isinstance(library, dict) else []
    summary = {
        "matched": 0,
        "unmatched": [],
        "skipped": 0,
        "failed": [],
    }
    total = len(works)
    for position, work in enumerate(works, 1):
        if not isinstance(work, dict):
            continue
        existing = work.get("metadata")
        if isinstance(existing, dict) and existing.get("id"):
            # 手动绑定永远不被自动拉取覆盖；只补缺时已有元数据的也跳过
            if existing.get("manual") or only_missing:
                summary["skipped"] += 1
                continue
        title = str(work.get("title", ""))
        _log(log, f"[{position}/{total}] 查询元数据 {title}")
        try:
            subject = _match_metadata(work, timeout=timeout)
            if subject is None:
                summary["unmatched"].append(title)
                continue
            _fetch_and_store(work, subject, index_file=index_file, timeout=timeout)
            summary["matched"] += 1
        except MetadataError as exc:
            summary["failed"].append({"title": title, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 单个作品失败不该中断整批
            summary["failed"].append({"title": title, "error": f"{type(exc).__name__}: {exc}"})
    if isinstance(library, dict):
        library["stats"] = _index_stats(library)
    return summary


def search_subjects(keyword: str, *, limit: int = 8, timeout: int = 20) -> list[dict]:
    """给管理页的「手动匹配元数据」用：搜索候选条目。"""
    items = bangumi_search(keyword, limit=limit, timeout=timeout)
    out: list[dict] = []
    for item in items:
        images = item.get("images") or {}
        cover = ""
        if isinstance(images, dict):
            cover = images.get("large") or images.get("medium") or images.get("small") or ""
        out.append(
            {
                "id": item.get("id"),
                "name": str(item.get("name") or ""),
                "name_cn": str(item.get("name_cn") or ""),
                "date": str(item.get("date") or ""),
                "summary": str(item.get("summary") or ""),
                "cover": cover,
            }
        )
    return out


def bind_metadata(
    library: dict,
    work_id: str,
    subject_id: int,
    *,
    index_file: str | os.PathLike[str] | None = None,
    timeout: int = 20,
) -> dict:
    """手动把某部作品绑定到指定的 Bangumi 条目。"""
    work = None
    for item in library.get("works", []) if isinstance(library, dict) else []:
        if item.get("id") == work_id:
            work = item
            break
    if work is None:
        raise MetadataError(f"找不到作品：{work_id}")
    detail = bangumi_subject(int(subject_id), timeout=timeout)
    metadata = _fetch_and_store(
        work, detail, index_file=index_file, timeout=timeout, fetch_detail=False
    )
    metadata["manual"] = True
    library["stats"] = _index_stats(library)
    return metadata


def unbind_metadata(library: dict, work_id: str) -> bool:
    for item in library.get("works", []) if isinstance(library, dict) else []:
        if item.get("id") == work_id:
            item["metadata"] = None
            library["stats"] = _index_stats(library)
            return True
    return False
