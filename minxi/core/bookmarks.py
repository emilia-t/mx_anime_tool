"""视频书签与标签管理：默认标签配色、自定义标签、书签增删改查与按动漫 / 季分组。

纯标准库实现，界面、播放器与单元测试共用；不依赖 Qt。

数据保存在 ``%APPDATA%\\minxi\\bookmarks.json``（与 ``watch.json`` 同目录）：

* ``custom_tags``：用户自建标签 ``[{name, color, group, created_at}]``；``group`` 为
  所属标签分组（空表示归入「自定义」组）；
* ``tag_groups``：用户自建标签分组 ``[{name, created_at}]``（默认分组内置在
  ``DEFAULT_TAG_GROUPS``，不可改名或删除）；
* ``groups``：用户自建书签分组 ``[{name, created_at}]``；
* ``bookmarks``：书签列表，每条记录视频路径、时间点、标签（第一个为主标签）、
  说明备注、所属分组以及动漫 / 季 / 集等元信息；``id`` 为整数且自动递增，
  仅作内部识别用途，不在界面展示；
* ``next_id``：下一个可用的书签整数 id（删除书签后不回收，保持单调递增）。

默认标签及其默认颜色内置在 ``DEFAULT_TAG_GROUPS``；默认标签颜色可在配置
``bookmark_tag_colors`` 里覆盖（设置页 / 书签管理页的「标签管理」窗口写入）。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config as config_mod
from . import fs

BOOKMARK_FILE_NAME = "bookmarks.json"
CUSTOM_GROUP = "自定义"
DEFAULT_TAG_COLOR = "#9E9E9E"
DEFAULT_INK = "#0B1118"
LIGHT_INK = "#FFFFFF"
TAG_NAME_MAX = 24
TAG_GROUP_NAME_MAX = 12
GROUP_NAME_MAX = 16
UNGROUPED_GROUP = "未分组"

# 默认标签分组（组名, ((标签名, 建议颜色), ...)）
DEFAULT_TAG_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "高燃/战斗",
        (
            ("高燃战斗", "#FF6B35"),
            ("特效爆炸", "#FF3D00"),
            ("高能预警", "#FFA000"),
            ("名场面", "#FFB300"),
        ),
    ),
    (
        "作画/演出",
        (
            ("神作画", "#00BFA5"),
            ("转场", "#00ACC1"),
            ("BGM神插入", "#7C4DFF"),
            ("声优演技", "#5C6BC0"),
            ("作画崩坏", "#8D6E63"),
        ),
    ),
    (
        "剧情/叙事",
        (
            ("剧情反转", "#D81B60"),
            ("伏笔回收", "#8E24AA"),
            ("值得二刷", "#3949AB"),
        ),
    ),
    (
        "情绪/感受",
        (
            ("泪目", "#42A5F5"),
            ("催泪", "#1E88E5"),
            ("治愈", "#43A047"),
            ("致郁", "#546E7A"),
            ("刀", "#C62828"),
            ("糖", "#F06292"),
        ),
    ),
    (
        "搞笑/梗",
        (
            ("爆笑", "#FDD835"),
            ("沙雕", "#FB8C00"),
            ("颜艺", "#9CCC65"),
        ),
    ),
    (
        "恋爱/关系",
        (
            ("告白", "#F48FB1"),
            ("发糖", "#EC407A"),
        ),
    ),
    (
        "功能/提示",
        (
            ("片尾彩蛋", "#6D4C41"),
            ("下集预告", "#78909C"),
            ("建议跳过", "#9E9E9E"),
        ),
    ),
)

DEFAULT_TAG_ORDER: tuple[str, ...] = tuple(
    name for _group, tags in DEFAULT_TAG_GROUPS for name, _color in tags
)
DEFAULT_TAG_COLORS: dict[str, str] = {
    name: color for _group, tags in DEFAULT_TAG_GROUPS for name, color in tags
}
TAG_GROUPS: dict[str, str] = {
    name: group for group, tags in DEFAULT_TAG_GROUPS for name, _color in tags
}

# 语义预设色板：新建标签 / 修改默认标签颜色时直接点选（名称, 色值）
PRESET_COLORS: tuple[tuple[str, str], ...] = (
    ("正红", "#E53935"),
    ("橙红", "#FF3D00"),
    ("燃橙", "#FF6B35"),
    ("琥珀", "#FFA000"),
    ("金黄", "#FFB300"),
    ("亮黄", "#FDD835"),
    ("黄绿", "#9CCC65"),
    ("草绿", "#43A047"),
    ("青绿", "#00BFA5"),
    ("青蓝", "#00ACC1"),
    ("天蓝", "#42A5F5"),
    ("海蓝", "#1E88E5"),
    ("靛蓝", "#5C6BC0"),
    ("深蓝", "#3949AB"),
    ("紫", "#7C4DFF"),
    ("深紫", "#8E24AA"),
    ("玫红", "#D81B60"),
    ("玫粉", "#EC407A"),
    ("粉红", "#F06292"),
    ("浅粉", "#F48FB1"),
    ("深红", "#C62828"),
    ("棕", "#6D4C41"),
    ("灰棕", "#8D6E63"),
    ("蓝灰", "#78909C"),
    ("中性灰", "#9E9E9E"),
    ("墨黑", "#263238"),
)

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


# ------------------------------------------------------------------ 颜色 / 文本工具


def normalize_color(value: object) -> str:
    """把颜色收敛成 ``#RRGGBB``（大写）；无效或空返回空字符串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("#"):
        text = "#" + text
    body = text[1:]
    if len(body) == 3 and all(ch in _HEX_DIGITS for ch in body):
        body = "".join(ch * 2 for ch in body)
    if len(body) != 6 or any(ch not in _HEX_DIGITS for ch in body):
        return ""
    return "#" + body.upper()


def is_valid_color(value: object) -> bool:
    return bool(normalize_color(value))


def _relative_luminance(color: str) -> float:
    channels: list[float] = []
    for index in (1, 3, 5):
        raw = int(color[index : index + 2], 16) / 255.0
        channels.append(
            raw / 12.92 if raw <= 0.04045 else ((raw + 0.055) / 1.055) ** 2.4
        )
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ink(color: object) -> str:
    """在给定底色上返回对比度更高的文字色（深墨 / 白）。"""
    normalized = normalize_color(color) or DEFAULT_TAG_COLOR
    luminance = _relative_luminance(normalized)
    # 白字对比度 1.05 / (L + 0.05)，深墨字 (L + 0.05) / 0.05；白字更优当且仅当 L <= 0.179
    return LIGHT_INK if luminance <= 0.179 else DEFAULT_INK


def clean_tag_name(raw: object) -> str:
    """去掉首尾空白并把连续空白压成一个空格。"""
    return " ".join(str(raw or "").split())


def query_matches_bookmark_id(query: object, bookmark_id: object) -> bool:
    """搜索框按 ID 查询书签：支持 42 / #42 / NO.42 / id42 / 042。"""
    text = str(query or "").strip().casefold()
    if not text:
        return False
    try:
        target = int(bookmark_id)
    except (TypeError, ValueError):
        return False
    if target <= 0:
        return False
    if text.startswith("#"):
        text = text[1:].strip()
    elif text.startswith("no."):
        text = text[3:].strip()
    elif text.startswith("id"):
        text = text[2:].strip(" .:#")
    if not text.isdigit():
        return False
    return int(text) == target


def is_explicit_bookmark_id_query(query: object) -> bool:
    """显式 ID 查询前缀：#42 / NO.42 / id42。"""
    text = str(query or "").strip().casefold()
    return text.startswith(("#", "no.", "id"))


def plain_id_literal_matches(query: object, bookmark_id: object) -> bool:
    """纯数字查询与书签 ID 字面一致（42 只匹配 id=42，不做 02→2 归一化）。"""
    text = str(query or "").strip()
    if not text.isdigit():
        return False
    try:
        return str(int(bookmark_id)) == text
    except (TypeError, ValueError):
        return False


def _keyword_matches_bookmark(
    bookmark: dict,
    keyword: str,
    haystack: list,
    strict_id: bool,
    literal_id_hit: bool,
) -> bool:
    if strict_id:
        return query_matches_bookmark_id(keyword, bookmark.get("id"))
    if literal_id_hit:
        return plain_id_literal_matches(keyword, bookmark.get("id"))
    return any(keyword in str(part).casefold() for part in haystack)


def format_time(milliseconds: int | float | None) -> str:
    """毫秒 → ``MM:SS``（满一小时为 ``H:MM:SS``）。"""
    try:
        total = max(0, int(milliseconds or 0)) // 1000
    except (TypeError, ValueError):
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_clock(milliseconds: int | float | None) -> str:
    """毫秒 → 固定 ``HH:MM:SS``（列表 / 悬停详情用）。"""
    try:
        total = max(0, int(milliseconds or 0)) // 1000
    except (TypeError, ValueError):
        total = 0
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def parse_time_text(text: object) -> int | None:
    """把 ``MM:SS`` / ``H:MM:SS`` / 纯秒数解析成毫秒；格式非法返回 ``None``。"""
    raw = str(text or "").strip().replace("：", ":").replace(" ", "")
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        return None
    values: list[int] = []
    for part in parts:
        if not part or not part.isdigit():
            return None
        values.append(int(part))
    if len(values) == 1:
        seconds = values[0]
    elif len(values) == 2:
        minutes, seconds = values
        if seconds >= 60:
            return None
        seconds += minutes * 60
    else:
        hours, minutes, seconds = values
        if minutes >= 60 or seconds >= 60:
            return None
        seconds += hours * 3600 + minutes * 60
    return max(0, seconds * 1000)


def video_key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


# ------------------------------------------------------------------ 读写


def default_path() -> Path:
    return config_mod.app_dir() / BOOKMARK_FILE_NAME


def _empty() -> dict:
    return {
        "version": 1,
        "next_id": 1,
        "custom_tags": [],
        "tag_groups": [],
        "groups": [],
        "bookmarks": [],
    }


def _parse_bookmark_id(value: object) -> int:
    """把书签 id 解析为正整数；非法或非正数返回 0（视为缺失）。"""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    if isinstance(value, float):
        return int(value) if value.is_integer() and value > 0 else 0
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            number = int(text)
            return number if number > 0 else 0
    return 0


def _int(value: object, default: int = 0) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _clock(value: object, default: float = 0.0) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _normalize_custom_tags(raw: object) -> list[dict]:
    tags: list[dict] = []
    seen = {name.casefold() for name in DEFAULT_TAG_COLORS}
    if not isinstance(raw, list):
        return tags
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = clean_tag_name(entry.get("name"))
        color = normalize_color(entry.get("color"))
        if not name or len(name) > TAG_NAME_MAX or not color:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(
            {
                "name": name,
                "color": color,
                "group": clean_tag_name(entry.get("group")),
                "created_at": _clock(entry.get("created_at")),
            }
        )
    return tags


def _reserved_tag_groups() -> frozenset[str]:
    names = {group.casefold() for group, _tags in DEFAULT_TAG_GROUPS}
    names.add(CUSTOM_GROUP.casefold())
    return frozenset(names)


def _normalize_tag_groups(raw: object) -> list[dict]:
    groups: list[dict] = []
    seen = set(_reserved_tag_groups())
    if not isinstance(raw, list):
        return groups
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = clean_tag_name(entry.get("name"))
        if not name or len(name) > TAG_GROUP_NAME_MAX:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        groups.append({"name": name, "created_at": _clock(entry.get("created_at"))})
    return groups


def _normalize_groups(raw: object) -> list[dict]:
    groups: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return groups
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = clean_tag_name(entry.get("name"))
        if not name or len(name) > GROUP_NAME_MAX:
            continue
        key = name.casefold()
        if key in seen or key == UNGROUPED_GROUP.casefold():
            continue
        seen.add(key)
        groups.append({"name": name, "created_at": _clock(entry.get("created_at"))})
    return groups


def _normalize_bookmark(entry: object, known_tags: dict[str, str]) -> dict | None:
    if not isinstance(entry, dict):
        return None
    video_path = str(entry.get("video_path") or "").strip()
    if not video_path:
        return None
    raw_tags = entry.get("tags")
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    tags: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_tags, list):
        for raw in raw_tags:
            name = known_tags.get(clean_tag_name(raw).casefold())
            if not name or name in seen:
                continue
            seen.add(name)
            tags.append(name)
    note = str(entry.get("note") or "").strip()
    group = clean_tag_name(entry.get("group"))
    anime = str(entry.get("anime") or "").strip()
    season = str(entry.get("season") or "").strip()
    episode = str(entry.get("episode") or "").strip()
    work_id = str(entry.get("work_id") or "").strip()
    return {
        "id": _parse_bookmark_id(entry.get("id")),
        "video_path": video_path,
        "position_ms": _int(entry.get("position_ms")),
        "duration_ms": _int(entry.get("duration_ms")),
        "tags": tags,
        "note": note,
        "group": group,
        "anime": anime,
        "season": season,
        "season_index": _int(entry.get("season_index")),
        "episode": episode,
        "work_id": work_id,
        "created_at": _clock(entry.get("created_at")),
        "updated_at": _clock(entry.get("updated_at")),
    }


def load(path: str | os.PathLike[str] | None = None) -> dict:
    """读取书签数据；文件缺失或损坏时返回空结构，不抛异常。"""
    target = Path(path) if path is not None else default_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(raw, dict):
        return _empty()
    data = _empty()
    data["custom_tags"] = _normalize_custom_tags(raw.get("custom_tags"))
    data["tag_groups"] = _normalize_tag_groups(raw.get("tag_groups"))
    data["groups"] = _normalize_groups(raw.get("groups"))
    # 自定义标签的分组归一化：内置分组用规范名；引用但未登记的标签分组自动补登记；
    # 超长或指向保留名的分组归回「自定义」（空字符串）。
    builtin_tags_group = {group.casefold(): group for group, _tags in DEFAULT_TAG_GROUPS}
    custom_group_names = {g["name"].casefold(): g["name"] for g in data["tag_groups"]}
    for tag in data["custom_tags"]:
        name = tag.get("group") or ""
        if not name:
            tag["group"] = ""
            continue
        key = name.casefold()
        if key == CUSTOM_GROUP.casefold():
            tag["group"] = ""
            continue
        canonical = builtin_tags_group.get(key) or custom_group_names.get(key)
        if canonical is None:
            if len(name) > TAG_GROUP_NAME_MAX or key in _reserved_tag_groups():
                tag["group"] = ""
                continue
            data["tag_groups"].append({"name": name, "created_at": 0.0})
            custom_group_names[key] = name
            canonical = name
        tag["group"] = canonical
    known: dict[str, str] = {name.casefold(): name for name in DEFAULT_TAG_ORDER}
    for tag in data["custom_tags"]:
        known.setdefault(tag["name"].casefold(), tag["name"])
    seen_ids: set[int] = set()
    pending_ids: list[dict] = []
    raw_bookmarks = raw.get("bookmarks")
    if isinstance(raw_bookmarks, list):
        for entry in raw_bookmarks:
            bookmark = _normalize_bookmark(entry, known)
            if bookmark is None:
                continue
            bookmark_id = int(bookmark["id"])
            if bookmark_id and bookmark_id not in seen_ids:
                seen_ids.add(bookmark_id)
            else:
                # 旧数据（如字符串 id）或重复 / 非法 id：稍后统一补发递增整数 id
                bookmark["id"] = 0
                pending_ids.append(bookmark)
            data["bookmarks"].append(bookmark)
    next_id = max(seen_ids, default=0) + 1
    stored_next = _parse_bookmark_id(raw.get("next_id"))
    if stored_next > next_id:
        next_id = stored_next
    for bookmark in pending_ids:
        bookmark["id"] = next_id
        next_id += 1
    data["next_id"] = max(next_id, 1)
    # 书签里引用了但 groups 列表缺失的分组自动补登记（兼容手工编辑 / 旧数据）
    group_names = {g["name"].casefold(): g["name"] for g in data["groups"]}
    for bookmark in data["bookmarks"]:
        name = bookmark.get("group") or ""
        if not name:
            continue
        key = name.casefold()
        if key == UNGROUPED_GROUP.casefold():
            bookmark["group"] = ""
            continue
        canonical = group_names.get(key)
        if canonical is None:
            len_ok = len(name) <= GROUP_NAME_MAX
            if not len_ok:
                bookmark["group"] = ""
                continue
            data["groups"].append({"name": name, "created_at": 0.0})
            group_names[key] = name
            canonical = name
        bookmark["group"] = canonical
    return data


def save(data: dict, path: str | os.PathLike[str] | None = None) -> Path:
    """原子写入书签数据（先写临时文件再替换），返回实际路径。"""
    target = Path(path) if path is not None else default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, target)
    return target


# ------------------------------------------------------------------ 书签仓库


class BookmarkStore:
    """书签与标签的内存视图：全局唯一实例由主窗口持有，播放器 / 书签管理共用。"""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        cfg: config_mod.Config | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else default_path()
        self.cfg = cfg
        self._fallback_overrides: dict[str, str] = {}
        self.data = load(self.path)

    # ------------------------------------------------------------------ 标签

    def reload(self) -> None:
        self.data = load(self.path)

    def _overrides(self) -> dict[str, str]:
        raw: object = {}
        if self.cfg is not None:
            raw = getattr(self.cfg, "bookmark_tag_colors", {}) or {}
        else:
            raw = self._fallback_overrides
        result: dict[str, str] = {}
        if isinstance(raw, dict):
            for name, color in raw.items():
                key = str(name or "").strip()
                if key not in DEFAULT_TAG_COLORS:
                    continue
                normalized = normalize_color(color)
                if normalized:
                    result[key] = normalized
        return result

    def default_tags(self) -> list[dict]:
        overrides = self._overrides()
        return [
            {
                "name": name,
                "color": overrides.get(name, DEFAULT_TAG_COLORS[name]),
                "default_color": DEFAULT_TAG_COLORS[name],
                "group": TAG_GROUPS[name],
                "builtin": True,
                "overridden": name in overrides
                and overrides.get(name) != DEFAULT_TAG_COLORS[name],
            }
            for name in DEFAULT_TAG_ORDER
        ]

    def custom_tags(self) -> list[dict]:
        return [
            {
                "name": str(tag.get("name") or ""),
                "color": str(tag.get("color") or DEFAULT_TAG_COLOR),
                "group": str(tag.get("group") or "") or CUSTOM_GROUP,
                "builtin": False,
                "created_at": float(tag.get("created_at") or 0.0),
            }
            for tag in self.data.get("custom_tags") or []
            if isinstance(tag, dict)
        ]

    def all_tags(self) -> list[dict]:
        return self.default_tags() + self.custom_tags()

    def find_tag(self, name: object) -> dict | None:
        text = clean_tag_name(name)
        if not text:
            return None
        key = text.casefold()
        for tag in self.all_tags():
            if tag["name"].casefold() == key:
                return tag
        return None

    def tag_color(self, name: object) -> str:
        tag = self.find_tag(name)
        return str(tag["color"]) if tag is not None else DEFAULT_TAG_COLOR

    def create_tag(self, name: object, color: object, group: object = "") -> dict:
        """新建自定义标签：名称全局唯一、必须有合法颜色；可指定所属标签分组。"""
        clean = clean_tag_name(name)
        if not clean:
            raise ValueError("标签名称不能为空。")
        if len(clean) > TAG_NAME_MAX:
            raise ValueError(f"标签名称最多 {TAG_NAME_MAX} 个字。")
        key = clean.casefold()
        for tag in self.all_tags():
            if tag["name"].casefold() == key:
                raise ValueError(
                    f"标签「{clean}」已存在；默认标签与自定义标签全局唯一，不能重复创建。"
                )
        normalized = normalize_color(color)
        if not normalized:
            raise ValueError("请为标签选择颜色（例如 #FF6B35）。")
        canonical_group = self._canonical_tag_group(group)
        entry = {
            "name": clean,
            "color": normalized,
            "group": canonical_group,
            "created_at": time.time(),
        }
        self.data.setdefault("custom_tags", []).append(entry)
        self._save()
        return dict(entry)

    def set_custom_tag_group(self, name: object, group: object) -> dict:
        """把自定义标签移到指定标签分组；``""`` / 「自定义」表示归入「自定义」组。"""
        target = self.find_tag(name)
        if target is None or target.get("builtin"):
            raise ValueError("只能调整自定义标签的分组。")
        canonical_group = self._canonical_tag_group(group)
        key = target["name"].casefold()
        for entry in self.data.get("custom_tags") or []:
            if isinstance(entry, dict) and clean_tag_name(entry.get("name")).casefold() == key:
                entry["group"] = canonical_group
                self._save()
                return dict(entry)
        raise ValueError("标签不存在。")

    def set_custom_tag_color(self, name: object, color: object) -> dict:
        target = self.find_tag(name)
        if target is None or target.get("builtin"):
            raise ValueError("只能修改自定义标签的颜色。")
        normalized = normalize_color(color)
        if not normalized:
            raise ValueError("请为标签选择颜色（例如 #FF6B35）。")
        for entry in self.data.get("custom_tags") or []:
            if isinstance(entry, dict) and clean_tag_name(entry.get("name")).casefold() == (
                target["name"].casefold()
            ):
                entry["color"] = normalized
                self._save()
                return dict(entry)
        raise ValueError("标签不存在。")

    def delete_custom_tag(self, name: object) -> bool:
        target = self.find_tag(name)
        if target is None:
            raise ValueError("标签不存在。")
        if target.get("builtin"):
            raise ValueError("默认标签不能删除。")
        key = target["name"].casefold()
        used = sum(
            1
            for bookmark in self.data.get("bookmarks") or []
            if any(str(tag).casefold() == key for tag in bookmark.get("tags") or [])
        )
        if used:
            raise ValueError(f"标签「{target['name']}」正被 {used} 个书签使用，请先修改这些书签。")
        tags = self.data.get("custom_tags") or []
        kept = [
            entry
            for entry in tags
            if not (
                isinstance(entry, dict)
                and clean_tag_name(entry.get("name")).casefold() == key
            )
        ]
        if len(kept) == len(tags):
            return False
        self.data["custom_tags"] = kept
        self._save()
        return True

    def set_default_tag_color(self, name: object, color: object) -> str:
        """修改默认标签颜色（写入 config.bookmark_tag_colors 并落盘配置）。"""
        key = str(name or "").strip()
        if key not in DEFAULT_TAG_COLORS:
            raise ValueError("只能修改内置默认标签的颜色。")
        normalized = normalize_color(color)
        if not normalized:
            raise ValueError("请为标签选择颜色（例如 #FF6B35）。")
        if self.cfg is not None:
            current = dict(getattr(self.cfg, "bookmark_tag_colors", {}) or {})
            current[key] = normalized
            self.cfg.bookmark_tag_colors = current
            try:
                self.cfg.save()
            except OSError:
                pass
        else:
            self._fallback_overrides[key] = normalized
        return normalized

    def reset_default_tag_color(self, name: object) -> None:
        key = str(name or "").strip()
        if key not in DEFAULT_TAG_COLORS:
            return
        if self.cfg is not None:
            current = dict(getattr(self.cfg, "bookmark_tag_colors", {}) or {})
            if key in current:
                current.pop(key, None)
                self.cfg.bookmark_tag_colors = current
                try:
                    self.cfg.save()
                except OSError:
                    pass
        else:
            self._fallback_overrides.pop(key, None)

    def reset_default_tag_colors(self) -> None:
        if self.cfg is not None:
            self.cfg.bookmark_tag_colors = {}
            try:
                self.cfg.save()
            except OSError:
                pass
        else:
            self._fallback_overrides.clear()

    # ------------------------------------------------------------------ 标签分组

    def tag_groups(self) -> list[dict]:
        """自定义标签分组（按创建顺序）及各组自定义标签数量。"""
        counts: dict[str, int] = {}
        for tag in self.custom_tags():
            name = str(tag.get("group") or "")
            if name and name != CUSTOM_GROUP:
                counts[name] = counts.get(name, 0) + 1
        result: list[dict] = []
        for entry in self.data.get("tag_groups") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            result.append(
                {
                    "name": name,
                    "created_at": float(entry.get("created_at") or 0.0),
                    "count": counts.get(name, 0),
                }
            )
        return result

    def find_tag_group(self, name: object) -> dict | None:
        text = clean_tag_name(name)
        if not text:
            return None
        key = text.casefold()
        if key in _reserved_tag_groups():
            return None
        for group in self.tag_groups():
            if str(group["name"]).casefold() == key:
                return group
        return None

    def tag_group_names(self) -> list[str]:
        """展示顺序：内置默认分组 → 自定义标签分组（创建顺序）→「自定义」兜底组。"""
        names = [group for group, _tags in DEFAULT_TAG_GROUPS]
        names.extend(str(group["name"]) for group in self.tag_groups())
        names.append(CUSTOM_GROUP)
        return names

    def _validate_tag_group_name(self, name: object, *, exclude: str = "") -> str:
        clean = clean_tag_name(name)
        if not clean:
            raise ValueError("分组名称不能为空。")
        if len(clean) > TAG_GROUP_NAME_MAX:
            raise ValueError(f"分组名称最多 {TAG_GROUP_NAME_MAX} 个字。")
        key = clean.casefold()
        if key == CUSTOM_GROUP.casefold():
            raise ValueError(f"「{CUSTOM_GROUP}」是保留分组名，请换一个名称。")
        for builtin_group, _tags in DEFAULT_TAG_GROUPS:
            if builtin_group.casefold() == key:
                raise ValueError(f"「{builtin_group}」是内置标签分组，请换一个名称。")
        excluded = exclude.casefold()
        for entry in self.data.get("tag_groups") or []:
            if not isinstance(entry, dict):
                continue
            existing = clean_tag_name(entry.get("name"))
            if existing.casefold() == key and existing.casefold() != excluded:
                raise ValueError(f"标签分组「{clean}」已存在，不能重复创建。")
        return clean

    def create_tag_group(self, name: object) -> dict:
        clean = self._validate_tag_group_name(name)
        entry = {"name": clean, "created_at": time.time()}
        self.data.setdefault("tag_groups", []).append(entry)
        self._save()
        return {"name": clean, "created_at": entry["created_at"], "count": 0}

    def rename_tag_group(self, old_name: object, new_name: object) -> dict:
        target = self.find_tag_group(old_name)
        if target is None:
            raise ValueError("标签分组不存在。")
        old = str(target["name"])
        clean = self._validate_tag_group_name(new_name, exclude=old)
        for entry in self.data.get("tag_groups") or []:
            if isinstance(entry, dict) and str(entry.get("name") or "") == old:
                entry["name"] = clean
                break
        for tag in self.data.get("custom_tags") or []:
            if isinstance(tag, dict) and str(tag.get("group") or "") == old:
                tag["group"] = clean
        self._save()
        return {"name": clean}

    def delete_tag_group(self, name: object) -> bool:
        """删除自定义标签分组；组内标签不删除，回到「自定义」分组。"""
        target = self.find_tag_group(name)
        if target is None:
            raise ValueError("标签分组不存在。")
        old = str(target["name"])
        groups = self.data.get("tag_groups") or []
        kept = [
            entry
            for entry in groups
            if not (isinstance(entry, dict) and str(entry.get("name") or "") == old)
        ]
        self.data["tag_groups"] = kept
        changed = False
        for tag in self.data.get("custom_tags") or []:
            if isinstance(tag, dict) and str(tag.get("group") or "") == old:
                tag["group"] = ""
                changed = True
        self._save()
        return len(kept) != len(groups) or changed

    def _canonical_tag_group(self, group: object) -> str:
        text = clean_tag_name(group)
        if not text or text.casefold() == CUSTOM_GROUP.casefold():
            return ""
        key = text.casefold()
        for builtin_group, _tags in DEFAULT_TAG_GROUPS:
            if builtin_group.casefold() == key:
                return builtin_group
        target = self.find_tag_group(text)
        if target is None:
            raise ValueError(f"标签分组「{text}」不存在。")
        return str(target["name"])

    # ------------------------------------------------------------------ 书签分组

    def groups(self) -> list[dict]:
        """全部自定义书签分组（按创建顺序）及各自书签数量。"""
        counts: dict[str, int] = {}
        for entry in self.data.get("bookmarks") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("group") or "").strip()
            if name:
                counts[name] = counts.get(name, 0) + 1
        result: list[dict] = []
        for entry in self.data.get("groups") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            result.append(
                {
                    "name": name,
                    "created_at": float(entry.get("created_at") or 0.0),
                    "count": counts.get(name, 0),
                }
            )
        return result

    def find_group(self, name: object) -> dict | None:
        text = clean_tag_name(name)
        if not text:
            return None
        key = text.casefold()
        if key == UNGROUPED_GROUP.casefold():
            return None
        for group in self.groups():
            if str(group["name"]).casefold() == key:
                return group
        return None

    def _validate_group_name(self, name: object, *, exclude: str = "") -> str:
        clean = clean_tag_name(name)
        if not clean:
            raise ValueError("分组名称不能为空。")
        if len(clean) > GROUP_NAME_MAX:
            raise ValueError(f"分组名称最多 {GROUP_NAME_MAX} 个字。")
        key = clean.casefold()
        if key == UNGROUPED_GROUP.casefold():
            raise ValueError(f"「{UNGROUPED_GROUP}」是保留名称，请换一个分组名称。")
        excluded = exclude.casefold()
        for entry in self.data.get("groups") or []:
            if not isinstance(entry, dict):
                continue
            existing = clean_tag_name(entry.get("name"))
            if existing.casefold() == key and existing.casefold() != excluded:
                raise ValueError(f"分组「{clean}」已存在，不能重复创建。")
        return clean

    def create_group(self, name: object) -> dict:
        clean = self._validate_group_name(name)
        entry = {"name": clean, "created_at": time.time()}
        self.data.setdefault("groups", []).append(entry)
        self._save()
        return dict(entry)

    def rename_group(self, old_name: object, new_name: object) -> dict:
        target = self.find_group(old_name)
        if target is None:
            raise ValueError("分组不存在。")
        clean = self._validate_group_name(new_name, exclude=str(target["name"]))
        old = str(target["name"])
        for entry in self.data.get("groups") or []:
            if isinstance(entry, dict) and str(entry.get("name") or "") == old:
                entry["name"] = clean
                break
        for bookmark in self.data.get("bookmarks") or []:
            if isinstance(bookmark, dict) and str(bookmark.get("group") or "") == old:
                bookmark["group"] = clean
                bookmark["updated_at"] = time.time()
        self._save()
        return {"name": clean}

    def delete_group(self, name: object) -> bool:
        target = self.find_group(name)
        if target is None:
            raise ValueError("分组不存在。")
        old = str(target["name"])
        groups = self.data.get("groups") or []
        kept = [
            entry
            for entry in groups
            if not (isinstance(entry, dict) and str(entry.get("name") or "") == old)
        ]
        self.data["groups"] = kept
        changed = False
        for bookmark in self.data.get("bookmarks") or []:
            if isinstance(bookmark, dict) and str(bookmark.get("group") or "") == old:
                bookmark["group"] = ""
                bookmark["updated_at"] = time.time()
                changed = True
        self._save()
        return len(kept) != len(groups) or changed

    def _canonical_group(self, group: object) -> str:
        text = clean_tag_name(group)
        if not text:
            return ""
        if text.casefold() == UNGROUPED_GROUP.casefold():
            return ""
        target = self.find_group(text)
        if target is None:
            raise ValueError(f"未知分组：{text}")
        return str(target["name"])

    # ------------------------------------------------------------------ 标签校验

    def _canonical_tags(self, tags: object) -> list[str]:
        raw_items = [tags] if isinstance(tags, str) else list(tags or [])
        canonical: list[str] = []
        seen: set[str] = set()
        for raw in raw_items:
            text = clean_tag_name(raw)
            if not text:
                continue
            tag = self.find_tag(text)
            if tag is None:
                raise ValueError(f"未知标签：{text}")
            name = tag["name"]
            if name in seen:
                continue
            seen.add(name)
            canonical.append(name)
        if not canonical:
            raise ValueError("请至少选择一个标签。")
        return canonical

    def _bookmark(self, bookmark_id: object) -> dict | None:
        target = _parse_bookmark_id(bookmark_id)
        if not target:
            return None
        for entry in self.data.get("bookmarks") or []:
            if isinstance(entry, dict) and _parse_bookmark_id(entry.get("id")) == target:
                return entry
        return None

    def _bump_next_id(self, used_id: int = 0) -> None:
        stored = _parse_bookmark_id(self.data.get("next_id"))
        max_existing = max(
            (
                _parse_bookmark_id(item.get("id"))
                for item in self.data.get("bookmarks") or []
                if isinstance(item, dict)
            ),
            default=0,
        )
        self.data["next_id"] = max(stored, max_existing + 1, int(used_id) + 1, 1)

    def _next_bookmark_id(self) -> int:
        self._bump_next_id()
        next_id = _parse_bookmark_id(self.data.get("next_id")) or 1
        self.data["next_id"] = next_id + 1
        return next_id

    def _save(self) -> None:
        try:
            save(self.data, self.path)
        except OSError:
            pass

    # ------------------------------------------------------------------ 书签

    def add_bookmark(
        self,
        video_path: object,
        position_ms: object,
        tags: object,
        note: object = "",
        *,
        anime: object = "",
        season: object = "",
        season_index: object = 0,
        episode: object = "",
        work_id: object = "",
        group: object = "",
        duration_ms: object = 0,
        bookmark_id: object = 0,
        when: float | None = None,
    ) -> dict:
        path_text = str(video_path or "").strip()
        if not path_text:
            raise ValueError("视频路径不能为空。")
        canonical = self._canonical_tags(tags)
        group_name = self._canonical_group(group)
        now = time.time() if when is None else float(when)
        existing_ids = {
            _parse_bookmark_id(item.get("id"))
            for item in self.data.get("bookmarks") or []
            if isinstance(item, dict)
        }
        entry_id = _parse_bookmark_id(bookmark_id)
        if not entry_id or entry_id in existing_ids:
            entry_id = self._next_bookmark_id()
        else:
            self._bump_next_id(entry_id)
        entry = {
            "id": entry_id,
            "video_path": path_text,
            "position_ms": _int(position_ms),
            "duration_ms": _int(duration_ms),
            "tags": canonical,
            "note": str(note or "").strip(),
            "group": group_name,
            "anime": str(anime or "").strip(),
            "season": str(season or "").strip(),
            "season_index": _int(season_index),
            "episode": str(episode or "").strip(),
            "work_id": str(work_id or "").strip(),
            "created_at": now,
            "updated_at": now,
        }
        self.data.setdefault("bookmarks", []).append(entry)
        self._save()
        return self._copy(entry)

    @staticmethod
    def _copy(entry: dict) -> dict:
        copied = dict(entry)
        copied["tags"] = list(entry.get("tags") or [])
        return copied

    def update_bookmark(
        self,
        bookmark_id: object,
        *,
        tags: object | None = None,
        note: object | None = None,
        primary_tag: object | None = None,
        position_ms: object | None = None,
        duration_ms: object | None = None,
        anime: object | None = None,
        season: object | None = None,
        season_index: object | None = None,
        episode: object | None = None,
        video_path: object | None = None,
        work_id: object | None = None,
        group: object | None = None,
    ) -> dict:
        entry = self._bookmark(bookmark_id)
        if entry is None:
            raise KeyError(f"书签不存在：{bookmark_id}")
        if tags is not None:
            entry["tags"] = self._canonical_tags(tags)
        if primary_tag is not None:
            target = self.find_tag(primary_tag)
            if target is None:
                raise ValueError(f"未知标签：{clean_tag_name(primary_tag)}")
            name = target["name"]
            if name not in entry["tags"]:
                raise ValueError("主标签必须在已选标签中。")
            entry["tags"] = [name] + [tag for tag in entry["tags"] if tag != name]
        if note is not None:
            entry["note"] = str(note).strip()
        if group is not None:
            entry["group"] = self._canonical_group(group)
        if position_ms is not None:
            entry["position_ms"] = _int(position_ms)
        if duration_ms is not None:
            entry["duration_ms"] = _int(duration_ms)
        if anime is not None:
            entry["anime"] = str(anime).strip()
        if season is not None:
            entry["season"] = str(season).strip()
        if season_index is not None:
            entry["season_index"] = _int(season_index)
        if episode is not None:
            entry["episode"] = str(episode).strip()
        if video_path is not None:
            text = str(video_path).strip()
            if text:
                entry["video_path"] = text
        if work_id is not None:
            entry["work_id"] = str(work_id).strip()
        entry["updated_at"] = time.time()
        self._save()
        return self._copy(entry)

    def set_primary_tag(self, bookmark_id: object, tag_name: object) -> dict:
        return self.update_bookmark(bookmark_id, primary_tag=tag_name)

    def delete_bookmark(self, bookmark_id: object) -> bool:
        target = _parse_bookmark_id(bookmark_id)
        if not target:
            return False
        items = self.data.get("bookmarks") or []
        kept = [
            entry
            for entry in items
            if not (
                isinstance(entry, dict) and _parse_bookmark_id(entry.get("id")) == target
            )
        ]
        if len(kept) == len(items):
            return False
        self.data["bookmarks"] = kept
        self._save()
        return True

    def get_bookmark(self, bookmark_id: object) -> dict | None:
        entry = self._bookmark(bookmark_id)
        return self._copy(entry) if entry is not None else None

    def decorate(self, entry: dict) -> dict:
        """给书签补上当前配色与展示字段（主标签 / 主色 / 时间文本）。"""
        tags = [str(tag) for tag in entry.get("tags") or []]
        tag_items = [
            {
                "name": name,
                "color": self.tag_color(name),
                "ink": contrast_ink(self.tag_color(name)),
                "primary": index == 0,
            }
            for index, name in enumerate(tags)
        ]
        primary_color = tag_items[0]["color"] if tag_items else DEFAULT_TAG_COLOR
        decorated = self._copy(entry)
        decorated.update(
            {
                "tag_items": tag_items,
                "primary_tag": tag_items[0]["name"] if tag_items else "",
                "primary_color": primary_color,
                "primary_ink": contrast_ink(primary_color),
                "time_text": format_time(entry.get("position_ms")),
                "clock_text": format_clock(entry.get("position_ms")),
            }
        )
        return decorated

    def bookmarks(self) -> list[dict]:
        return [self.decorate(entry) for entry in self.data.get("bookmarks") or []]

    def bookmarks_for_video(self, video_path: object) -> list[dict]:
        key = video_key(video_path)
        items = [
            self.decorate(entry)
            for entry in self.data.get("bookmarks") or []
            if isinstance(entry, dict) and video_key(entry.get("video_path")) == key
        ]
        items.sort(
            key=lambda item: (
                int(item.get("position_ms") or 0),
                _parse_bookmark_id(item.get("id")),
            )
        )
        return items

    def tag_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.data.get("bookmarks") or []:
            if not isinstance(entry, dict):
                continue
            for tag in entry.get("tags") or []:
                name = str(tag)
                counts[name] = counts.get(name, 0) + 1
        return counts

    def grouped(self, query: object = "", tag: object = "", group: object = "") -> list[dict]:
        """按 动漫 → 季 → 书签 分组；支持关键词、标签与书签分组筛选。"""
        keyword = str(query or "").strip().casefold()
        tag_filter = clean_tag_name(tag).casefold()
        group_filter = clean_tag_name(group).casefold()
        entries = self.data.get("bookmarks") or []
        strict_id = is_explicit_bookmark_id_query(keyword)
        literal_id_hit = bool(keyword) and not strict_id and any(
            isinstance(entry, dict) and plain_id_literal_matches(keyword, entry.get("id"))
            for entry in entries
        )
        anime_map: dict[str, dict] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            bookmark = self.decorate(entry)
            if tag_filter and not any(
                item["name"].casefold() == tag_filter for item in bookmark["tag_items"]
            ):
                continue
            bookmark_group = str(bookmark.get("group") or "").strip()
            if group_filter:
                if group_filter == UNGROUPED_GROUP.casefold():
                    if bookmark_group:
                        continue
                elif bookmark_group.casefold() != group_filter:
                    continue
            if keyword:
                haystack = [
                    str(bookmark.get("id") or ""),
                    bookmark["anime"],
                    bookmark["season"],
                    bookmark["episode"],
                    os.path.basename(str(bookmark["video_path"])),
                    bookmark["video_path"],
                    bookmark["note"],
                    bookmark_group,
                    bookmark["time_text"],
                    bookmark["clock_text"],
                    *bookmark["tags"],
                ]
                if not _keyword_matches_bookmark(
                    bookmark, keyword, haystack, strict_id, literal_id_hit
                ):
                    continue
            anime = str(bookmark.get("anime") or "").strip() or "未分类动漫"
            season = str(bookmark.get("season") or "").strip() or "未分季"
            season_index = int(bookmark.get("season_index") or 0)
            anime_entry = anime_map.setdefault(
                anime, {"anime": anime, "seasons": {}, "count": 0}
            )
            season_entry = anime_entry["seasons"].setdefault(
                season,
                {
                    "season": season,
                    "season_index": season_index,
                    "bookmarks": [],
                    "count": 0,
                },
            )
            # 同一季名的季序号取最小非零值（避免手改过的条目把顺序拉乱）
            if season_index and (
                not season_entry["season_index"] or season_index < season_entry["season_index"]
            ):
                season_entry["season_index"] = season_index
            season_entry["bookmarks"].append(bookmark)
            season_entry["count"] += 1
            anime_entry["count"] += 1

        groups: list[dict] = []
        for anime in sorted(
            anime_map.values(), key=lambda item: fs.natural_key(item["anime"].casefold())
        ):
            seasons = sorted(
                anime["seasons"].values(),
                key=lambda item: (
                    item["season_index"] if item["season_index"] > 0 else 9999,
                    fs.natural_key(item["season"].casefold()),
                ),
            )
            for season in seasons:
                season["bookmarks"].sort(
                    key=lambda item: (
                        fs.natural_key(str(item.get("episode") or "").casefold()),
                        video_key(item.get("video_path")),
                        int(item.get("position_ms") or 0),
                        _parse_bookmark_id(item.get("id")),
                    )
                )
            groups.append(
                {
                    "anime": anime["anime"],
                    "count": anime["count"],
                    "seasons": seasons,
                }
            )
        return groups

    def grouped_by_group(self, query: object = "", tag: object = "", group: object = "") -> list[dict]:
        """按书签分组聚合：已分组按创建顺序在前，未分组殿后；组内再按动漫 / 季 / 集排序。"""
        keyword = str(query or "").strip().casefold()
        tag_filter = clean_tag_name(tag).casefold()
        group_filter = clean_tag_name(group).casefold()
        entries = self.data.get("bookmarks") or []
        strict_id = is_explicit_bookmark_id_query(keyword)
        literal_id_hit = bool(keyword) and not strict_id and any(
            isinstance(entry, dict) and plain_id_literal_matches(keyword, entry.get("id"))
            for entry in entries
        )
        order = [g["name"] for g in self.groups()]
        buckets: dict[str, list[dict]] = {name: [] for name in order}
        ungrouped: list[dict] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            bookmark = self.decorate(entry)
            if tag_filter and not any(
                item["name"].casefold() == tag_filter for item in bookmark["tag_items"]
            ):
                continue
            bookmark_group = str(bookmark.get("group") or "").strip()
            label = bookmark_group or UNGROUPED_GROUP
            if group_filter:
                if group_filter == UNGROUPED_GROUP.casefold():
                    if bookmark_group:
                        continue
                elif bookmark_group.casefold() != group_filter:
                    continue
            if keyword:
                haystack = [
                    str(bookmark.get("id") or ""),
                    label,
                    bookmark["anime"],
                    bookmark["season"],
                    bookmark["episode"],
                    os.path.basename(str(bookmark["video_path"])),
                    bookmark["video_path"],
                    bookmark["note"],
                    bookmark["time_text"],
                    bookmark["clock_text"],
                    *bookmark["tags"],
                ]
                if not _keyword_matches_bookmark(
                    bookmark, keyword, haystack, strict_id, literal_id_hit
                ):
                    continue
            if bookmark_group and bookmark_group in buckets:
                buckets[bookmark_group].append(bookmark)
            elif bookmark_group:
                buckets.setdefault(bookmark_group, []).append(bookmark)
            else:
                ungrouped.append(bookmark)

        def sort_key(item: dict):
            return (
                fs.natural_key(str(item.get("anime") or "未分类动漫").casefold()),
                int(item.get("season_index") or 0) if int(item.get("season_index") or 0) > 0 else 9999,
                fs.natural_key(str(item.get("season") or "未分季").casefold()),
                fs.natural_key(str(item.get("episode") or "").casefold()),
                video_key(item.get("video_path")),
                int(item.get("position_ms") or 0),
                _parse_bookmark_id(item.get("id")),
            )

        result: list[dict] = []
        for name in order:
            items = buckets.get(name) or []
            if not items:
                continue
            items.sort(key=sort_key)
            result.append({"group": name, "count": len(items), "bookmarks": items})
        for name, items in buckets.items():
            if name in order or not items:
                continue
            items.sort(key=sort_key)
            result.append({"group": name, "count": len(items), "bookmarks": items})
        if ungrouped:
            ungrouped.sort(key=sort_key)
            result.append(
                {"group": UNGROUPED_GROUP, "count": len(ungrouped), "bookmarks": ungrouped}
            )
        return result

    def stats(self) -> dict:
        bookmarks = self.data.get("bookmarks") or []
        anime = {
            str(item.get("anime") or "").strip() or "未分类动漫"
            for item in bookmarks
            if isinstance(item, dict)
        }
        seasons = {
            (
                str(item.get("anime") or "").strip() or "未分类动漫",
                str(item.get("season") or "").strip() or "未分季",
            )
            for item in bookmarks
            if isinstance(item, dict)
        }
        return {
            "bookmarks": len(bookmarks),
            "anime": len(anime),
            "seasons": len(seasons),
            "custom_tags": len(self.custom_tags()),
            "tag_groups": len(self.tag_groups()),
            "groups": len(self.groups()),
            "ungrouped": sum(
                1
                for item in bookmarks
                if isinstance(item, dict) and not str(item.get("group") or "").strip()
            ),
        }
