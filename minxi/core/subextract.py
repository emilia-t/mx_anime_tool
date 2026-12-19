"""MKV 内嵌字幕提取：递归扫描目录，把 .mkv 里的字幕流导出到视频同级目录。

命名规则（固定）：

* 基础名 = 源文件名从左往右第一个 ``.`` 之前的字符；
* 输出 = ``基础名 + ".extractmx" + "." + 语言代码 + "." + 标准字幕扩展名``；
* 语言代码由 Matroska 字幕轨的 Language 元数据规范化（日语 ``jp``、中文 ``zh``、
  英语 ``en``；无法确认 / und / 空 → ``cc``）；
* 同一 MKV 里多条字幕流生成同一文件名时，在扩展名前追加 ``.s01`` / ``.s02``…；
* 输出与源 MKV 同级，**绝不覆盖已有文件**（目标已存在则跳过并记录）。

文本字幕转成标准格式（ASS / SSA / SRT / WebVTT）；PGS 图形字幕解压后封装为
``.sup``（SUPer 格式）；VobSub / DVB 等暂不支持的图形字幕跳过并说明原因。
纯标准库实现：EBML 扫描复用 ``embed`` 的 mmap 思路，不依赖 ffmpeg。
"""

from __future__ import annotations

import html
import mmap
import os
import re
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import embed as embed_mod
from . import fs, lang, mkv

PREFIX = ".extractmx"
DEFAULT_LANG = "cc"
VIDEO_EXT = ".mkv"
DEFAULT_MAX_WORKERS = 8

# 进度事件阶段
EVENT_SCAN_START = "scan_start"
EVENT_SCAN_DONE = "scan_done"
EVENT_FILE_START = "file_start"
EVENT_STREAM = "stream"
EVENT_FILE_DONE = "file_done"
EVENT_DONE = "done"


class ExtractionCancelled(BaseException):
    """内部取消信号：继承 BaseException，避免被各处的 ``except Exception`` 吞掉。"""


class ExtractControl:
    """跨线程共享的 暂停 / 继续 / 取消 控制器。"""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._run = threading.Event()
        self._run.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def paused(self) -> bool:
        return not self._run.is_set() and not self._cancel.is_set()

    def pause(self) -> bool:
        """请求暂停；返回是否从「运行中」切换到了「暂停」。"""
        if self._cancel.is_set():
            return False
        was_running = self._run.is_set()
        self._run.clear()
        return was_running

    def resume(self) -> bool:
        """从暂停恢复；返回是否确实处于暂停状态。"""
        was_paused = not self._run.is_set()
        self._run.set()
        return was_paused

    def cancel(self) -> None:
        """请求取消（同时解除暂停，让阻塞中的工作线程尽快退出）。"""
        self._cancel.set()
        self._run.set()

    def checkpoint(self) -> None:
        """工作线程检查点：暂停时阻塞等待，取消时抛出 ``ExtractionCancelled``。"""
        while not self._run.wait(0.05):
            if self._cancel.is_set():
                break
        if self._cancel.is_set():
            raise ExtractionCancelled()


def _checkpoint(control: ExtractControl | None) -> None:
    if control is not None:
        control.checkpoint()

STATUS_EXTRACTED = "extracted"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"
STATUS_LABELS = {
    STATUS_EXTRACTED: "成功",
    STATUS_SKIPPED: "跳过",
    STATUS_FAILED: "失败",
}

# 编码 → 输出的标准扩展名 / 展示格式名
TEXT_FORMATS: dict[str, str] = {
    "S_TEXT/ASS": ".ass",
    "S_TEXT/SSA": ".ssa",
    "S_TEXT/UTF8": ".srt",
    "S_TEXT/ASCII": ".srt",
    "S_TEXT/WEBVTT": ".vtt",
}
GRAPHIC_FORMATS: dict[str, str] = {
    "S_HDMV/PGS": ".sup",
}
FORMAT_LABELS: dict[str, str] = {
    "S_TEXT/ASS": "ASS",
    "S_TEXT/SSA": "SSA",
    "S_TEXT/UTF8": "SRT",
    "S_TEXT/ASCII": "SRT",
    "S_TEXT/WEBVTT": "WebVTT",
    "S_HDMV/PGS": "PGS / SUP",
}
REASON_TEXT_UNSELECTED = "未选择文本字幕格式，已跳过"
REASON_GRAPHIC_UNSELECTED = "未选择图形字幕格式，已跳过"
_TEXT_EXTRA_CODECS = frozenset({"S_HDMV/TEXTST", "S_KATE"})
TEXT_TYPE = "text"
GRAPHIC_TYPE = "graphic"

UNSUPPORTED_REASONS: dict[str, str] = {
    "S_VOBSUB": "暂不支持 VobSub（.idx + .sub）图形字幕导出，已跳过",
    "S_VOBSUB/ZLIB": "暂不支持 VobSub（.idx + .sub）图形字幕导出，已跳过",
    "S_DVBSUB": "暂不支持 DVB 图形字幕导出，已跳过",
    "S_HDMV/TEXTST": "暂不支持 TextST 字幕导出，已跳过",
    "S_KATE": "暂不支持 Kate 字幕导出，已跳过",
}

# Matroska 元素 / 块（与 embed.py 一致）
ID_TIMECODE = embed_mod.ID_TIMECODE
ID_SIMPLE_BLOCK = embed_mod.ID_SIMPLE_BLOCK
ID_BLOCK_GROUP = embed_mod.ID_BLOCK_GROUP
ID_BLOCK = embed_mod.ID_BLOCK
ID_BLOCK_DURATION = embed_mod.ID_BLOCK_DURATION

_PGS_SEGMENT_TYPES = frozenset({0x14, 0x15, 0x16, 0x17, 0x80})
_ASS_TAG = re.compile(r"\{[^}]*\}")
_HTML_TAG = re.compile(r"<[^>]+>")

_ASS_FALLBACK = """[Script Info]
; Extracted by mx_anime_tool
ScriptType: v4.00+
WrapStyle: 0
PlayResX: 1920
PlayResY: 1080
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

_SSA_FALLBACK = """[Script Info]
; Extracted by mx_anime_tool
ScriptType: v4.00
Collisions: Normal
PlayResX: 640
PlayResY: 480

[V4 Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding
Style: Default,Arial,20,65535,65535,65535,0,0,0,1,2,0,2,10,10,10,0,1

[Events]
Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


# ------------------------------------------------------------------ 数据模型


@dataclass
class StreamResult:
    """一条字幕流（或整文件级的无字幕 / 失败记录）的处理结果。"""

    track_number: int = 0
    codec: str = ""
    language: str = ""
    lang_code: str = DEFAULT_LANG
    name: str = ""
    status: str = STATUS_SKIPPED
    target: Path | None = None
    ext: str = ""
    reason: str = ""
    event_count: int = 0
    format_label: str = ""

    @property
    def ok(self) -> bool:
        return self.status == STATUS_EXTRACTED

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    def to_dict(self) -> dict:
        return {
            "track_number": self.track_number,
            "codec": self.codec,
            "language": self.language,
            "lang_code": self.lang_code,
            "name": self.name,
            "status": self.status,
            "target": str(self.target) if self.target is not None else None,
            "ext": self.ext,
            "reason": self.reason,
            "event_count": self.event_count,
            "format_label": self.format_label,
        }


@dataclass
class FileResult:
    path: Path
    streams: list[StreamResult] = field(default_factory=list)
    error: str = ""

    @property
    def extracted(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_EXTRACTED)

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_SKIPPED)

    @property
    def failed(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_FAILED)

    @property
    def outputs(self) -> list[Path]:
        return [
            item.target
            for item in self.streams
            if item.status == STATUS_EXTRACTED and item.target is not None
        ]

    @property
    def status_label(self) -> str:
        if self.failed:
            return "部分失败" if self.extracted else "失败"
        if self.extracted:
            return "成功" if not self.skipped else "部分成功"
        return "跳过"

    def to_dict(self) -> dict:
        return {
            "path": str(self.path),
            "error": self.error,
            "status": self.status_label,
            "extracted": self.extracted,
            "skipped": self.skipped,
            "failed": self.failed,
            "streams": [item.to_dict() for item in self.streams],
        }


@dataclass
class ExtractEvent:
    """提取过程中的进度事件（工作线程里通过 ``on_event`` 发出）。"""

    stage: str
    total_files: int = 0
    done_files: int = 0
    path: Path | None = None
    files: list[Path] = field(default_factory=list)
    stream: StreamResult | None = None
    result: FileResult | None = None
    extracted: int = 0
    skipped: int = 0
    failed: int = 0
    cancelled: bool = False


@dataclass
class ExtractReport:
    root: Path
    files: list[FileResult] = field(default_factory=list)
    missing_root: bool = False
    error: str = ""
    cancelled: bool = False
    total_files: int = 0

    @property
    def files_scanned(self) -> int:
        return len(self.files)

    @property
    def streams(self) -> list[StreamResult]:
        return [item for file_result in self.files for item in file_result.streams]

    @property
    def extracted(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_EXTRACTED)

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_SKIPPED)

    @property
    def failed(self) -> int:
        return sum(1 for item in self.streams if item.status == STATUS_FAILED)

    @property
    def outputs(self) -> list[Path]:
        return [item.target for item in self.streams if item.ok and item.target is not None]

    @property
    def ok(self) -> bool:
        return not self.missing_root and not self.error

    def summary(self) -> str:
        if self.missing_root:
            return f"目录不存在：{self.root}"
        if self.error:
            return self.error
        if self.cancelled:
            total = max(self.total_files, len(self.files))
            return (
                f"已取消：完成 {len(self.files)}/{total} 个 MKV，"
                f"成功 {self.extracted} 条，跳过 {self.skipped} 条，"
                f"失败 {self.failed} 条"
            )
        if not self.files:
            return "没有找到 .mkv 文件"
        return (
            f"扫描 {len(self.files)} 个 MKV：成功 {self.extracted} 条，"
            f"跳过 {self.skipped} 条，失败 {self.failed} 条 · "
            f"输出 {self.extracted} 个字幕文件"
        )

    def to_dict(self) -> dict:
        return {
            "root": str(self.root),
            "missing_root": self.missing_root,
            "error": self.error,
            "cancelled": self.cancelled,
            "total_files": max(self.total_files, len(self.files)),
            "summary": self.summary(),
            "counts": {
                "files": len(self.files),
                "extracted": self.extracted,
                "skipped": self.skipped,
                "failed": self.failed,
                "outputs": len(self.outputs),
            },
            "outputs": [str(path) for path in self.outputs],
            "files": [item.to_dict() for item in self.files],
        }


# ------------------------------------------------------------------ 命名与语言


def base_name(path: str | os.PathLike[str]) -> str:
    """真正基础名：文件名从左往右第一个 ``.`` 之前的字符（不是最后一个后缀）。"""
    name = Path(path).name
    base = name.split(".", 1)[0]
    return base if base else name


def normalize_language(raw: object) -> str:
    """语言元数据 → 两位输出代码：ja→jp、zh→zh、en→en，其余已知语言用其代码，未知→cc。"""
    text = str(raw or "").strip().casefold()
    if not text:
        return DEFAULT_LANG
    for candidate in (text, text.replace("_", "-")):
        first = re.split(r"[\s,;/|]+", candidate, maxsplit=1)[0]
        if not first:
            continue
        for token in (first, first.split("-", 1)[0]):
            found = lang.token_of(token)
            if not found:
                continue
            code = found[0]
            if code == "ja":
                return "jp"
            if code == "zh":
                return "zh"
            if code and code != lang.UND and code in lang.LANG_LABELS:
                return code
    return DEFAULT_LANG


def output_target(
    mkv_path: Path,
    lang_code: str,
    ext: str,
    *,
    conflict_index: int | None = None,
) -> Path:
    """生成同级目录的输出路径；冲突时在扩展名前追加 .s01 / .s02。"""
    stem = f"{base_name(mkv_path)}{PREFIX}.{lang_code}"
    if conflict_index is not None:
        stem += f".s{conflict_index:02d}"
    return mkv_path.parent / f"{stem}{ext}"


def subtitle_category(codec: str) -> str:
    """字幕编码归类：``text`` 文本字幕 / ``graphic`` 图形字幕 / ``""`` 未知。"""
    upper = str(codec or "").strip().upper()
    if not upper:
        return ""
    if (
        upper in TEXT_FORMATS
        or upper.startswith("S_TEXT/")
        or upper in _TEXT_EXTRA_CODECS
    ):
        return TEXT_TYPE
    if upper in GRAPHIC_FORMATS or upper.startswith("S_"):
        return GRAPHIC_TYPE
    return ""


def codec_label(codec: str) -> str:
    upper = str(codec or "").strip().upper()
    if upper in FORMAT_LABELS:
        return FORMAT_LABELS[upper]
    if upper in UNSUPPORTED_REASONS:
        return mkv.Track(codec=str(codec or "").strip()).codec_label
    return str(codec or "").strip() or "未知编码"


# ------------------------------------------------------------------ 原始字幕块扫描


@dataclass
class _Block:
    start_ms: int
    duration_ms: int | None
    payload: bytes


def _block_ref(
    buf, content: int, end: int, wanted: set[int]
) -> tuple[int, int, bytes] | None:
    track, pos = embed_mod._read_vint(buf, content)
    if track is None or track not in wanted or pos + 3 > end:
        return None
    rel = int.from_bytes(buf[pos : pos + 2], "big", signed=True)
    flags = buf[pos + 2]
    if (flags >> 1) & 0x03:
        return None  # 字幕块不会分片打包，异常分片跳过
    return track, rel, bytes(buf[pos + 3 : end])


def _scan_cluster(
    buf,
    start: int,
    end: int,
    blocks: dict[int, list[_Block]],
    wanted: set[int],
    control: ExtractControl | None = None,
) -> str:
    pos = start
    cluster_ts = 0
    while pos < end:
        _checkpoint(control)
        eid, size, content, after = embed_mod._element(buf, pos)
        if eid is None or size is None or after is None:
            return "容器数据不完整，字幕流读取中断"
        if eid == ID_TIMECODE:
            cluster_ts = embed_mod._uint(buf, content, after)
        elif eid == ID_SIMPLE_BLOCK:
            item = _block_ref(buf, content, after, wanted)
            if item is not None:
                track, rel, payload = item
                blocks[track].append(
                    _Block(max(0, cluster_ts + rel), None, payload)
                )
        elif eid == ID_BLOCK_GROUP:
            gpos = content
            duration: int | None = None
            found: tuple[int, int, bytes] | None = None
            while gpos < after:
                gid, gsize, gcontent, gafter = embed_mod._element(buf, gpos)
                if gid is None or gsize is None or gafter is None:
                    return "容器数据不完整，字幕流读取中断"
                if gid == ID_BLOCK:
                    item = _block_ref(buf, gcontent, gafter, wanted)
                    if item is not None:
                        found = item
                elif gid == ID_BLOCK_DURATION and gsize <= 8:
                    duration = embed_mod._uint(buf, gcontent, gafter)
                gpos = gafter
            if found is not None:
                track, rel, payload = found
                blocks[track].append(
                    _Block(max(0, cluster_ts + rel), duration, payload)
                )
        pos = after
    return ""


def _scan_blocks(
    buf,
    total: int,
    wanted: set[int],
    control: ExtractControl | None = None,
) -> tuple[dict[int, list[_Block]], str]:
    blocks: dict[int, list[_Block]] = {number: [] for number in wanted}
    pos = 0
    seg_start = seg_end = 0
    while pos < total:
        _checkpoint(control)
        eid, size, content, after = embed_mod._element(buf, pos)
        if eid is None:
            return blocks, "容器结构不完整，未找到 Segment"
        if eid == embed_mod.ID_SEGMENT:
            seg_start = content
            seg_end = after if after is not None else total
            break
        if size is None or after is None:
            return blocks, "容器结构不完整，未找到 Segment"
        pos = after
    if seg_end <= seg_start:
        return blocks, "容器里没有字幕数据"
    pos = seg_start
    while pos < seg_end:
        _checkpoint(control)
        eid, size, content, after = embed_mod._element(buf, pos)
        if eid is None or size is None or after is None:
            return blocks, "容器数据不完整，字幕流读取中断"
        if eid == embed_mod.ID_CLUSTER:
            problem = _scan_cluster(buf, content, after, blocks, wanted, control)
            if problem:
                return blocks, problem
        pos = after
    return blocks, ""


def _collect_blocks(
    path: Path,
    wanted: set[int],
    control: ExtractControl | None = None,
) -> tuple[dict[int, list[_Block]], str]:
    if not wanted:
        return {}, ""
    try:
        with path.open("rb") as handle:
            total = os.fstat(handle.fileno()).st_size
            if total <= 0:
                return {}, "文件为空，无法读取字幕流"
            buf = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                return _scan_blocks(buf, total, wanted, control)
            finally:
                buf.close()
    except (OSError, ValueError) as exc:
        return {}, f"读取字幕流失败：{exc}"


# ------------------------------------------------------------------ 文本字幕解析 / 写出


@dataclass
class _Cue:
    start_ms: int
    end_ms: int
    text: str
    layer: int = 0
    style: str = "Default"
    actor: str = ""
    margin_l: int = 0
    margin_r: int = 0
    margin_v: int = 0
    effect: str = ""


def _int(text: object, default: int = 0) -> int:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return default


def _decode(payload: bytes) -> str:
    return payload.decode("utf-8", "replace").lstrip("\ufeff").rstrip("\r\n\x00")


def _resolve_cues(cues: list[_Cue]) -> list[_Cue]:
    cues.sort(key=lambda cue: cue.start_ms)
    for index, cue in enumerate(cues):
        if cue.end_ms > cue.start_ms:
            continue
        next_start = None
        for later in cues[index + 1 :]:
            if later.start_ms > cue.start_ms:
                next_start = later.start_ms
                break
        cue.end_ms = (
            next_start if next_start is not None else cue.start_ms + 3000
        )
    return cues


def _parse_ass_cues(
    blocks: Iterable[_Block], control: ExtractControl | None = None
) -> list[_Cue]:
    cues: list[_Cue] = []
    for index, block in enumerate(blocks):
        if index % 64 == 0:
            _checkpoint(control)
        text = _decode(block.payload)
        parts = text.split(",", 8)
        if len(parts) < 9:
            continue
        body = parts[8]
        if not body.strip():
            continue
        start = max(0, block.start_ms)
        duration = block.duration_ms if block.duration_ms and block.duration_ms > 0 else 0
        cues.append(
            _Cue(
                start_ms=start,
                end_ms=start + duration if duration else 0,
                text=body,
                layer=_int(parts[1], 0),
                style=parts[2].strip().lstrip("*") or "Default",
                actor=parts[3].strip(),
                margin_l=_int(parts[4], 0),
                margin_r=_int(parts[5], 0),
                margin_v=_int(parts[6], 0),
                effect=parts[7].strip(),
            )
        )
    return _resolve_cues(cues)


def _clean_plain(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = _ASS_TAG.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = html.unescape(text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _parse_plain_cues(
    blocks: Iterable[_Block], control: ExtractControl | None = None
) -> list[_Cue]:
    cues: list[_Cue] = []
    for index, block in enumerate(blocks):
        if index % 64 == 0:
            _checkpoint(control)
        body = _clean_plain(_decode(block.payload))
        if not body:
            continue
        start = max(0, block.start_ms)
        duration = block.duration_ms if block.duration_ms and block.duration_ms > 0 else 0
        cues.append(
            _Cue(
                start_ms=start,
                end_ms=start + duration if duration else 0,
                text=body,
            )
        )
    return _resolve_cues(cues)


def _ass_header(codec: str, private: bytes) -> tuple[str, bool]:
    """返回 (ASS/SSA 头部文本, Dialogue 是否用 SSA 的 Marked 格式)。

    部分字幕的 CodecPrivate 在 ``[Events]`` 之后还带 ``[Aegisub Extradata]`` /
    ``[Fonts]`` 等其他段；导出时把 ``[Events]`` 段整体挪到头部末尾，
    保证后面追加的 Dialogue 行落在 Events 段里。
    """
    default_format = "Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    raw = private.decode("utf-8", "replace").lstrip("\ufeff") if private else ""
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if "[Script Info]" in raw:
        lines = raw.split("\n")
        section_indexes = [
            index
            for index, line in enumerate(lines)
            if re.match(r"^\s*\[[^\]]+\]\s*$", line)
        ]
        events_pos = next(
            (
                slot
                for slot, index in enumerate(section_indexes)
                if lines[index].strip().lower() == "[events]"
            ),
            None,
        )
        if events_pos is not None and events_pos + 1 < len(section_indexes):
            start = section_indexes[events_pos]
            end = section_indexes[events_pos + 1]
            events_lines = lines[start:end]
            remaining = lines[:start] + lines[end:]
            while remaining and not remaining[-1].strip():
                remaining.pop()
            raw = (
                "\n".join(remaining).rstrip()
                + "\n\n"
                + "\n".join(events_lines).strip()
            )
        if "[Events]" not in raw:
            raw = raw + "\n\n[Events]\nFormat: " + default_format + "\n"
        else:
            before, after = raw.split("[Events]", 1)
            if not re.search(r"(?im)^Format\s*:", after):
                raw = before + "[Events]\nFormat: " + default_format + "\n" + after.lstrip("\n")
        event_part = raw.split("[Events]", 1)[1]
        match = re.search(r"(?im)^Format\s*:\s*(.+)$", event_part)
        first = (match.group(1).split(",", 1)[0].strip().lower() if match else "layer")
        return raw.rstrip() + "\n", first == "marked"
    if codec.upper() == "S_TEXT/SSA":
        return _SSA_FALLBACK, True
    return _ASS_FALLBACK, False


def _ass_time(ms: int) -> str:
    centis = max(0, int(round(ms / 10.0)))
    hours, rem = divmod(centis, 360000)
    minutes, rem = divmod(rem, 6000)
    seconds, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{cs:02d}"


def _format_ass(
    codec: str,
    blocks: list[_Block],
    private: bytes,
    control: ExtractControl | None = None,
) -> tuple[bytes, int, str]:
    cues = _parse_ass_cues(blocks, control)
    if not cues:
        return b"", 0, ""
    header, marked = _ass_header(codec, private)
    lines = [header.rstrip("\n")]
    for cue in cues:
        start = _ass_time(cue.start_ms)
        end = _ass_time(cue.end_ms)
        if marked:
            lines.append(
                f"Dialogue: Marked=0,{start},{end},{cue.style},{cue.actor},"
                f"{cue.margin_l:04d},{cue.margin_r:04d},{cue.margin_v:04d},"
                f"{cue.effect},{cue.text}"
            )
        else:
            lines.append(
                f"Dialogue: {cue.layer},{start},{end},{cue.style},{cue.actor},"
                f"{cue.margin_l:04d},{cue.margin_r:04d},{cue.margin_v:04d},"
                f"{cue.effect},{cue.text}"
            )
    return ("\n".join(lines) + "\n").encode("utf-8"), len(cues), (
        "SSA" if codec.upper() == "S_TEXT/SSA" else "ASS"
    )


def _srt_time(ms: int) -> str:
    total = max(0, int(ms))
    hours, rem = divmod(total, 3600000)
    minutes, rem = divmod(rem, 60000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _vtt_time(ms: int) -> str:
    return _srt_time(ms).replace(",", ".")


def _format_srt(
    blocks: list[_Block], control: ExtractControl | None = None
) -> tuple[bytes, int, str]:
    cues = _parse_plain_cues(blocks, control)
    if not cues:
        return b"", 0, ""
    chunks = []
    for index, cue in enumerate(cues, 1):
        chunks.append(
            f"{index}\n{_srt_time(cue.start_ms)} --> {_srt_time(cue.end_ms)}\n{cue.text}\n"
        )
    return ("\n".join(chunks)).encode("utf-8"), len(cues), "SRT"


def _format_vtt(
    blocks: list[_Block], control: ExtractControl | None = None
) -> tuple[bytes, int, str]:
    cues = _parse_plain_cues(blocks, control)
    if not cues:
        return b"", 0, ""
    chunks = ["WEBVTT\n"]
    for cue in cues:
        text = cue.text.replace("-->", "->")
        chunks.append(f"{_vtt_time(cue.start_ms)} --> {_vtt_time(cue.end_ms)}\n{text}\n")
    return ("\n".join(chunks) + "\n").encode("utf-8"), len(cues), "WebVTT"


def _format_text(
    codec: str,
    blocks: list[_Block],
    private: bytes,
    control: ExtractControl | None = None,
) -> tuple[bytes, int, str]:
    upper = codec.upper()
    if upper in ("S_TEXT/UTF8", "S_TEXT/ASCII"):
        return _format_srt(blocks, control)
    if upper == "S_TEXT/WEBVTT":
        return _format_vtt(blocks, control)
    return _format_ass(codec, blocks, private, control)


# ------------------------------------------------------------------ 图形字幕（PGS → SUP）


def _pgs_payload(payload: bytes) -> bytes:
    """Matroska 的 PGS 块通常是 zlib 压缩的 PGS 段序列；解压失败按未压缩处理。"""
    if not payload:
        return b""
    try:
        return zlib.decompress(payload)
    except zlib.error:
        return payload


def _format_sup(
    blocks: list[_Block], control: ExtractControl | None = None
) -> tuple[bytes, int, str]:
    """把 PGS 块封装成标准 SUPer（.sup）：PG + PTS + DTS + 段类型 + 段长 + 数据。"""
    out = bytearray()
    packets = 0
    for index, block in enumerate(blocks):
        if index % 32 == 0:
            _checkpoint(control)
        raw = _pgs_payload(block.payload)
        if not raw:
            continue
        pts = max(0, int(block.start_ms)) * 90  # 90 kHz
        if pts > 0xFFFFFFFF:
            pts = 0xFFFFFFFF
        stamp = pts.to_bytes(4, "big")
        pos = 0
        while pos < len(raw):
            if pos + 3 > len(raw):
                raise ValueError("PGS 段头不完整")
            seg_type = raw[pos]
            seg_size = int.from_bytes(raw[pos + 1 : pos + 3], "big")
            end = pos + 3 + seg_size
            if seg_type not in _PGS_SEGMENT_TYPES or end > len(raw):
                raise ValueError("PGS 段结构异常")
            out += b"PG" + stamp + stamp + raw[pos:end]
            packets += 1
            pos = end
    if not out:
        return b"", 0, ""
    return bytes(out), packets, "PGS / SUP"


# ------------------------------------------------------------------ 单文件 / 目录提取


def _write_exclusive(target: Path, data: bytes) -> None:
    """独占创建目标并写盘；目标已存在时抛 FileExistsError，绝不覆盖。

    写入中途失败时清掉自己刚创建的不完整文件，避免下次被误当成「已有字幕」跳过。
    """
    if target.exists():
        raise FileExistsError(str(target))
    created = False
    try:
        with target.open("xb") as handle:
            created = True
            handle.write(data)
            handle.flush()
    except FileExistsError:
        raise
    except Exception:
        if created:
            try:
                target.unlink()
            except OSError:
                pass
        raise


def _make_skip(track: mkv.Track | None, reason: str, *, codec: str = "") -> StreamResult:
    if track is None:
        return StreamResult(track_number=0, status=STATUS_SKIPPED, reason=reason)
    return StreamResult(
        track_number=track.number,
        codec=codec or track.codec,
        language=track.language,
        lang_code=normalize_language(track.language),
        name=track.name,
        status=STATUS_SKIPPED,
        reason=reason,
    )


def _notify(on_stream, stream: StreamResult) -> None:
    if on_stream is None:
        return
    try:
        on_stream(stream)
    except Exception:  # noqa: BLE001 - 回调异常不能打断提取
        pass


def extract_file(
    raw_path: str | os.PathLike[str],
    *,
    control: ExtractControl | None = None,
    on_stream: Callable[[StreamResult], None] | None = None,
    include_text: bool = True,
    include_graphic: bool = True,
) -> FileResult:
    """提取一个 MKV 里的内嵌字幕流到同目录；任何异常都收敛到结果，不向上抛。

    传入 ``control`` 时支持协作式暂停 / 取消（取消抛 ``ExtractionCancelled``）；
    每条字幕流状态落定后调用 ``on_stream`` 报告，便于界面实时显示已提取的字幕。
    ``include_text`` / ``include_graphic`` 按字幕类型过滤：未选中的类型直接跳过，
    既不读取容器字幕块也不解码（图形字幕默认不提取可明显提速）。
    """
    path = Path(raw_path)
    result = FileResult(path=path)
    _checkpoint(control)
    try:
        info = mkv.read_info(path)
    except Exception as exc:  # noqa: BLE001 - 坏文件不能把工具带崩
        message = f"读取 MKV 失败：{type(exc).__name__}: {exc}"
        result.error = message
        result.streams.append(_make_skip(None, message))
        result.streams[-1].status = STATUS_FAILED
        _notify(on_stream, result.streams[-1])
        return result
    _checkpoint(control)
    if not info.ok:
        message = info.error or "无法读取 MKV 容器"
        result.error = message
        failed = _make_skip(None, message)
        failed.status = STATUS_FAILED
        result.streams.append(failed)
        _notify(on_stream, failed)
        return result

    tracks = info.subtitles
    if not tracks:
        skipped = _make_skip(None, "没有内嵌字幕流")
        result.streams.append(skipped)
        _notify(on_stream, skipped)
        return result

    needed: set[int] = set()
    for track in tracks:
        upper = (track.codec or "").strip().upper()
        if track.encrypted:
            continue
        category = subtitle_category(upper)
        if category == TEXT_TYPE and not include_text:
            continue
        if category == GRAPHIC_TYPE and not include_graphic:
            continue
        if upper in TEXT_FORMATS or upper in GRAPHIC_FORMATS:
            needed.add(int(track.number))
    blocks_by_track: dict[int, list[_Block]] = {}
    scan_problem = ""
    if needed:
        blocks_by_track, scan_problem = _collect_blocks(path, needed, control)

    pending: list[tuple[StreamResult, bytes]] = []
    for track in tracks:
        _checkpoint(control)
        codec = (track.codec or "").strip()
        upper = codec.upper()
        stream = StreamResult(
            track_number=int(track.number),
            codec=codec,
            language=track.language,
            lang_code=normalize_language(track.language),
            name=track.name,
        )
        result.streams.append(stream)
        category = subtitle_category(codec)
        if category == TEXT_TYPE and not include_text:
            stream.status = STATUS_SKIPPED
            stream.reason = REASON_TEXT_UNSELECTED
            _notify(on_stream, stream)
            continue
        if category == GRAPHIC_TYPE and not include_graphic:
            stream.status = STATUS_SKIPPED
            stream.reason = REASON_GRAPHIC_UNSELECTED
            _notify(on_stream, stream)
            continue
        if track.encrypted:
            stream.status = STATUS_SKIPPED
            stream.reason = "字幕轨已加密，无法提取"
            _notify(on_stream, stream)
            continue
        if upper in TEXT_FORMATS:
            stream.ext = TEXT_FORMATS[upper]
            stream.format_label = FORMAT_LABELS.get(upper, upper)
            if scan_problem:
                stream.status = STATUS_FAILED
                stream.reason = scan_problem
                _notify(on_stream, stream)
                continue
            blocks = blocks_by_track.get(int(track.number), [])
            if not blocks:
                stream.status = STATUS_SKIPPED
                stream.reason = "字幕流里没有可提取的文本内容"
                _notify(on_stream, stream)
                continue
            try:
                data, count, label = _format_text(
                    upper, blocks, track.codec_private, control
                )
            except ExtractionCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - 解析坏字幕只算失败
                stream.status = STATUS_FAILED
                stream.reason = f"解析 / 转换失败：{type(exc).__name__}: {exc}"
                _notify(on_stream, stream)
                continue
            if not data or count <= 0:
                stream.status = STATUS_SKIPPED
                stream.reason = "字幕流里没有可提取的文本内容"
                _notify(on_stream, stream)
                continue
            stream.format_label = label or stream.format_label
            stream.event_count = count
            pending.append((stream, data))
            continue
        if upper in GRAPHIC_FORMATS:
            stream.ext = GRAPHIC_FORMATS[upper]
            stream.format_label = FORMAT_LABELS.get(upper, upper)
            if scan_problem:
                stream.status = STATUS_FAILED
                stream.reason = scan_problem
                _notify(on_stream, stream)
                continue
            blocks = blocks_by_track.get(int(track.number), [])
            if not blocks:
                stream.status = STATUS_SKIPPED
                stream.reason = "图形字幕流里没有可提取的内容"
                _notify(on_stream, stream)
                continue
            try:
                data, count, label = _format_sup(blocks, control)
            except ExtractionCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - PGS 数据坏了只算失败
                stream.status = STATUS_FAILED
                stream.reason = f"PGS 解压 / 封装失败：{type(exc).__name__}: {exc}"
                _notify(on_stream, stream)
                continue
            if not data or count <= 0:
                stream.status = STATUS_SKIPPED
                stream.reason = "图形字幕流里没有可提取的内容"
                _notify(on_stream, stream)
                continue
            stream.format_label = label
            stream.event_count = count
            pending.append((stream, data))
            continue
        # 加密以外的不支持编码 / 图形字幕：跳过并说明原因
        stream.status = STATUS_SKIPPED
        if upper in UNSUPPORTED_REASONS:
            stream.reason = UNSUPPORTED_REASONS[upper]
        elif upper.startswith("S_TEXT/"):
            stream.reason = f"暂不支持的字幕编码：{codec or '未知'}"
        elif upper.startswith("S_"):
            stream.reason = f"暂不支持的字幕编码：{codec or '未知'}（图形字幕）"
        else:
            stream.reason = f"暂不支持的字幕编码：{codec or '未知'}"
        _notify(on_stream, stream)

    # 同一 MKV 多条字幕流生成同名文件时，按流顺序追加 .s01 / .s02…
    groups: dict[tuple[str, str], list[int]] = {}
    for index, (stream, _data) in enumerate(pending):
        groups.setdefault((stream.lang_code, stream.ext), []).append(index)
    positions: dict[int, int | None] = {}
    for indexes in groups.values():
        if len(indexes) <= 1:
            positions[indexes[0]] = None
        else:
            for ordinal, index in enumerate(indexes, 1):
                positions[index] = ordinal

    for index, (stream, data) in enumerate(pending):
        target = output_target(
            path, stream.lang_code, stream.ext, conflict_index=positions[index]
        )
        stream.target = target
        try:
            _write_exclusive(target, data)
        except FileExistsError:
            stream.status = STATUS_SKIPPED
            stream.reason = "目标文件已存在，跳过（不覆盖已有文件）"
        except OSError as exc:
            stream.status = STATUS_FAILED
            stream.reason = f"写入失败：{exc.strerror or exc}"
        else:
            stream.status = STATUS_EXTRACTED
            stream.reason = ""
        _notify(on_stream, stream)
    return result


# ------------------------------------------------------------------ 目录扫描 / 报告


def scan_mkv_files(
    root: str | os.PathLike[str], *, recursive: bool = True
) -> list[Path]:
    """递归找出目录下所有 .mkv（扩展名不区分大小写），自然排序稳定输出。"""
    directory = Path(root).expanduser()
    if not directory.is_dir():
        return []
    found: list[Path] = []
    if not recursive:
        try:
            children = sorted(
                (item for item in directory.iterdir() if item.is_file()),
                key=lambda item: fs.natural_key(item.name.casefold()),
            )
        except OSError:
            return []
        for item in children:
            if item.suffix.lower() == VIDEO_EXT:
                found.append(item)
        return found
    try:
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames.sort(key=lambda name: fs.natural_key(name.casefold()))
            for name in sorted(filenames, key=lambda item: fs.natural_key(item.casefold())):
                if Path(name).suffix.lower() == VIDEO_EXT:
                    found.append(Path(dirpath) / name)
    except OSError:
        return found
    return found


def resolve_workers(workers: int | None = None) -> int:
    """并发提取线程数：默认按 CPU 核数取 2~8 个，可显式指定。"""
    if workers is None:
        cpu = os.cpu_count() or 2
        return max(2, min(DEFAULT_MAX_WORKERS, cpu))
    try:
        value = int(workers)
    except (TypeError, ValueError):
        value = 1
    return max(1, value)


def _emit(on_event, event: ExtractEvent) -> None:
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:  # noqa: BLE001 - 进度回调异常不能打断提取
        pass


def extract_dir(
    root: str | os.PathLike[str],
    *,
    recursive: bool = True,
    workers: int | None = None,
    control: ExtractControl | None = None,
    on_event: Callable[[ExtractEvent], None] | None = None,
    include_text: bool = True,
    include_graphic: bool = True,
) -> ExtractReport:
    """扫描目录，多线程提取每个 MKV 的内嵌字幕；不抛异常，问题写进报告。

    * 先递归扫描出所有 ``.mkv``，再用线程池并发提取（默认 2~8 个线程）；
    * ``on_event`` 报告扫描完成 / 文件开始 / 字幕流结果 / 文件完成 / 结束等进度事件；
    * ``control`` 支持暂停（继续）与取消；取消后只保留已完成文件的结果，
      未完成文件不写出字幕，``report.cancelled`` 为 True；
    * ``include_text`` / ``include_graphic`` 选择提取文本字幕还是图形字幕
      （默认都提取；界面默认只提文本，避免图形字幕耗时的位图解码 / 封装）。
    """
    raw = str(root or "").strip()
    directory = Path(raw).expanduser() if raw else Path(".")
    report = ExtractReport(root=directory)
    try:
        if not directory.is_dir():
            report.missing_root = True
            return report
    except OSError:
        report.missing_root = True
        return report
    _emit(on_event, ExtractEvent(stage=EVENT_SCAN_START))
    try:
        files = scan_mkv_files(directory, recursive=recursive)
    except OSError as exc:
        report.error = f"扫描目录失败：{exc}"
        return report

    total = len(files)
    report.total_files = total
    _emit(
        on_event,
        ExtractEvent(stage=EVENT_SCAN_DONE, total_files=total, files=list(files)),
    )
    if not files:
        _emit(
            on_event,
            ExtractEvent(
                stage=EVENT_DONE,
                total_files=0,
                cancelled=bool(control is not None and control.cancelled),
            ),
        )
        return report

    lock = threading.Lock()
    results: dict[int, FileResult] = {}
    state = {"done": 0, "extracted": 0, "skipped": 0, "failed": 0}

    def snapshot() -> dict[str, int]:
        with lock:
            return dict(state)

    def task(index: int, path: Path) -> None:
        if control is not None and control.cancelled:
            return
        try:
            _checkpoint(control)
            snap = snapshot()
            _emit(
                on_event,
                ExtractEvent(
                    stage=EVENT_FILE_START,
                    total_files=total,
                    done_files=snap["done"],
                    path=path,
                    extracted=snap["extracted"],
                    skipped=snap["skipped"],
                    failed=snap["failed"],
                ),
            )

            def on_stream(stream: StreamResult) -> None:
                live = snapshot()
                _emit(
                    on_event,
                    ExtractEvent(
                        stage=EVENT_STREAM,
                        total_files=total,
                        done_files=live["done"],
                        path=path,
                        stream=stream,
                        extracted=live["extracted"],
                        skipped=live["skipped"],
                        failed=live["failed"],
                    ),
                )

            result = extract_file(
                path,
                control=control,
                on_stream=on_stream,
                include_text=include_text,
                include_graphic=include_graphic,
            )
        except ExtractionCancelled:
            return
        except Exception as exc:  # noqa: BLE001 - 单文件异常不影响其他 MKV
            result = FileResult(path=path, error=f"{type(exc).__name__}: {exc}")
            stream = _make_skip(None, result.error)
            stream.status = STATUS_FAILED
            result.streams.append(stream)
        with lock:
            results[index] = result
            state["done"] += 1
            state["extracted"] += result.extracted
            state["skipped"] += result.skipped
            state["failed"] += result.failed
            snap = dict(state)
        _emit(
            on_event,
            ExtractEvent(
                stage=EVENT_FILE_DONE,
                total_files=total,
                done_files=snap["done"],
                path=path,
                result=result,
                extracted=snap["extracted"],
                skipped=snap["skipped"],
                failed=snap["failed"],
            ),
        )

    worker_count = min(resolve_workers(workers), total)
    with ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="minxi-subextract"
    ) as pool:
        futures = [pool.submit(task, index, path) for index, path in enumerate(files)]
        for future in futures:
            try:
                future.result()
            except ExtractionCancelled:
                pass

    report.files = [results[index] for index in sorted(results)]
    report.cancelled = bool(control is not None and control.cancelled)
    snap = snapshot()
    _emit(
        on_event,
        ExtractEvent(
            stage=EVENT_DONE,
            total_files=total,
            done_files=snap["done"],
            extracted=snap["extracted"],
            skipped=snap["skipped"],
            failed=snap["failed"],
            cancelled=report.cancelled,
        ),
    )
    return report


def log_entries(report: ExtractReport) -> list[tuple[str, str]]:
    """把报告展开成终端日志：逐条成功（含输出路径）/ 跳过 / 失败原因 + 汇总。"""
    entries: list[tuple[str, str]] = []
    if report.missing_root:
        return [(f"目录不存在：{report.root}", "error")]
    if report.error:
        return [(report.error, "error")]
    for file_result in report.files:
        rel = file_result.path
        try:
            rel = file_result.path.relative_to(report.root)
        except ValueError:
            pass
        rel_text = rel.as_posix()
        for stream in file_result.streams:
            where = (
                f"{rel_text} · 轨 #{stream.track_number}"
                if stream.track_number
                else rel_text
            )
            if stream.status == STATUS_EXTRACTED:
                entries.append(
                    (
                        f"[成功] {where} → {stream.target}"
                        f"（{stream.format_label or stream.ext.lstrip('.').upper()} · "
                        f"{stream.event_count} 条）",
                        "ok",
                    )
                )
            elif stream.status == STATUS_SKIPPED:
                entries.append((f"[跳过] {where}：{stream.reason}", "warn"))
            else:
                entries.append((f"[失败] {where}：{stream.reason}", "error"))
    level = (
        "error"
        if report.failed
        else ("warn" if report.cancelled else ("ok" if report.extracted else "warn"))
    )
    entries.append((report.summary(), level))
    if report.extracted:
        entries.append(
            (
                "输出位置：与各源 .mkv 文件同级目录（文件名带 .extractmx 标记，已存在同名文件不覆盖）",
                "info",
            )
        )
    return entries


def format_log(report: ExtractReport) -> str:
    """纯文本日志（CLI 调试 / 测试 / 剪贴板用）。"""
    return "\n".join(text for text, _level in log_entries(report))
