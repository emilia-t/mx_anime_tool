"""读取视频容器里的内嵌字幕（MKV / WebM）。

播放器除了同目录外挂字幕，也应该能显示容器内嵌的字幕轨（如 Matroska 的
``S_TEXT/ASS``、``S_TEXT/UTF8``）。这里只做低层解封装：按 EBML 结构跳过
视频/音频块，只取出字幕轨的时间与原始载荷，再交给 ``player.py`` 统一清洗
成 ``SubtitleTrack``。

* 支持 Matroska 文本字幕：``S_TEXT/ASS`` / ``S_TEXT/SSA``（块内为
  ``ReadOrder,Layer,Style,Name,MarginL,MarginR,MarginV,Effect,Text``）、
  ``S_TEXT/UTF8`` / ``S_TEXT/ASCII`` / ``S_TEXT/WEBVTT``；
* 支持 Matroska 图形字幕 ``S_HDMV/PGS``：把每个块的原始字节（zlib 压缩的
  PGS 段序列）连同时间轴收进 ``image_blocks``，由 ``player.py`` 复用
  ``.sup`` 的解析器解码成 ``ImageCue``；其他图形字幕（VobSub / DVB 等）
  仍返回带 ``error`` 的占位轨道，菜单不会把它当作可选字幕；
* 纯标准库 + ``mmap``，坏文件 / 截断文件容错，不抛异常给播放页。
"""

from __future__ import annotations

import mmap
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import mkv

ID_SEGMENT = mkv.ID_SEGMENT
ID_CLUSTER = mkv.ID_CLUSTER
ID_TRACKS = mkv.ID_TRACKS
ID_TRACK_ENTRY = mkv.ID_TRACK_ENTRY

ID_TIMECODE = 0xE7
ID_SIMPLE_BLOCK = 0xA3
ID_BLOCK_GROUP = 0xA0
ID_BLOCK = 0xA1
ID_BLOCK_DURATION = 0x9B

_TEXT_KINDS = {
    "S_TEXT/ASS": "ass",
    "S_TEXT/SSA": "ssa",
    "S_TEXT/UTF8": "srt",
    "S_TEXT/ASCII": "srt",
    "S_TEXT/WEBVTT": "vtt",
}
# 图形字幕：只收集原始块，位图由 player.py 的 .sup 解析器统一解码。
_IMAGE_KINDS = {
    "S_HDMV/PGS": "pgs",
}


@dataclass
class RawSubtitleEvent:
    """一个字幕块：起始毫秒 + 结束毫秒（可能尚未解析，等于起始） + 样式 + 原文。"""

    start_ms: int
    end_ms: int
    style: str = ""
    text: str = ""
    effect: str = ""


@dataclass
class RawSubtitleTrack:
    """容器中的一条字幕轨。``error`` 非空表示无法作为字幕显示。

    文本字幕把每条事件放进 ``events``；PGS 图形字幕把每个原始块（zlib 压缩的
    PGS 段序列）连同时钟放进 ``image_blocks``，交给 ``player.py`` 解码成位图。
    """

    number: int
    codec: str
    kind: str = ""
    name: str = ""
    language: str = ""
    default: bool = False
    forced: bool = False
    events: list[RawSubtitleEvent] = field(default_factory=list)
    # 图形字幕块：(起始毫秒, 时长毫秒或 None, 原始载荷字节)
    image_blocks: list[tuple[int, int | None, bytes]] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.events or self.image_blocks)


def _vint_length(first: int) -> int:
    for length in range(1, 9):
        if first & (0x80 >> (length - 1)):
            return length
    return 0


def _read_vint(buf, pos: int) -> tuple[int | None, int]:
    """读一个 EBML 变长整数（去掉长度标记位）；读不到返回 (None, pos)。"""
    if pos < 0 or pos >= len(buf):
        return None, pos
    first = buf[pos]
    length = _vint_length(first)
    if length == 0 or pos + length > len(buf):
        return None, pos
    value = first & (0xFF >> length)
    for index in range(1, length):
        value = (value << 8) | buf[pos + index]
    return value, pos + length


def _element(buf, pos: int) -> tuple[int | None, int | None, int, int | None]:
    """解析一个 EBML 元素头，返回 ``(id, size, content_pos, after_pos)``。

    size 未知（长度字段全 1）时 ``size`` 为 None、``after_pos`` 也为 None。
    """
    if pos < 0 or pos >= len(buf):
        return None, None, pos, None
    id_len = _vint_length(buf[pos])
    if id_len == 0 or pos + id_len >= len(buf):
        return None, None, pos, None
    element_id = int.from_bytes(buf[pos : pos + id_len], "big")
    size_pos = pos + id_len
    size_len = _vint_length(buf[size_pos])
    if size_len == 0 or size_pos + size_len > len(buf):
        return None, None, pos, None
    size = buf[size_pos] & (0xFF >> size_len)
    for index in range(1, size_len):
        size = (size << 8) | buf[size_pos + index]
    content = size_pos + size_len
    if size == (1 << (7 * size_len)) - 1:
        return element_id, None, content, None
    after = content + size
    if after > len(buf):
        return element_id, size, content, None
    return element_id, size, content, after


def _uint(buf, start: int, end: int) -> int:
    if end <= start:
        return 0
    return int.from_bytes(buf[start:end], "big")


def _record_block(
    raw: RawSubtitleTrack,
    start_ms: int,
    duration_ms: int | None,
    payload: bytes,
) -> None:
    if raw.kind == "pgs":
        # 图形字幕不做文本解码：留下原始块（可能是 zlib 压缩的 PGS 段序列），
        # 时间轴连同时长一起交给 player.py 的 SUP 解析器。
        if payload:
            raw.image_blocks.append((max(0, int(start_ms)), duration_ms, payload))
        return
    if raw.kind in ("ass", "ssa"):
        text = payload.decode("utf-8", "replace").rstrip("\x00")
        parts = text.split(",", 8)
        if len(parts) < 9:
            return
        style = parts[2].strip().lstrip("*")
        effect = parts[7].strip()
        body = parts[8]
    else:
        style = ""
        effect = ""
        body = payload.decode("utf-8", "replace").rstrip("\x00")
    if not body.strip():
        return
    end_ms = start_ms + duration_ms if duration_ms and duration_ms > 0 else start_ms
    raw.events.append(
        RawSubtitleEvent(
            start_ms=max(0, int(start_ms)),
            end_ms=max(0, int(end_ms)),
            style=style,
            text=body,
            effect=effect,
        )
    )


def _scan_block_payload(
    buf,
    content: int,
    end: int,
    states: dict[int, RawSubtitleTrack],
) -> tuple[int | None, int, int, bytes | None]:
    """解析 Block 头；只有目标文本字幕轨才复制正文。"""
    track, pos = _read_vint(buf, content)
    if track is None or track not in states or pos + 3 > end:
        return None, 0, 0, None
    rel = int.from_bytes(buf[pos : pos + 2], "big", signed=True)
    flags = buf[pos + 2]
    lacing = (flags >> 1) & 0x03
    if lacing:
        return track, rel, flags, None  # 字幕轨几乎不会分片打包，忽略异常分片
    return track, rel, flags, bytes(buf[pos + 3 : end])


def _scan_cluster(
    buf,
    start: int,
    end: int,
    states: dict[int, RawSubtitleTrack],
) -> None:
    pos = start
    cluster_ts = 0
    while pos < end:
        eid, size, content, after = _element(buf, pos)
        if eid is None or size is None or after is None:
            break
        if eid == ID_TIMECODE:
            cluster_ts = _uint(buf, content, after)
        elif eid == ID_SIMPLE_BLOCK:
            track, rel, _flags, payload = _scan_block_payload(buf, content, after, states)
            if track in states and payload is not None:
                _record_block(states[track], cluster_ts + rel, None, payload)
        elif eid == ID_BLOCK_GROUP:
            gpos = content
            duration: int | None = None
            block: tuple[int | None, int, bytes | None] = (None, 0, None)
            while gpos < after:
                gid, gsize, gcontent, gafter = _element(buf, gpos)
                if gid is None or gsize is None or gafter is None:
                    break
                if gid == ID_BLOCK:
                    track, rel, _flags, payload = _scan_block_payload(
                        buf, gcontent, gafter, states
                    )
                    if track in states:
                        block = (track, rel, payload)
                elif gid == ID_BLOCK_DURATION and gsize <= 8:
                    duration = _uint(buf, gcontent, gafter)
                gpos = gafter
            track, rel, payload = block
            if track in states and payload is not None:
                _record_block(states[track], cluster_ts + rel, duration, payload)
        pos = after


def _resolve_events(raw: RawSubtitleTrack) -> None:
    events = raw.events
    events.sort(key=lambda event: event.start_ms)
    for index, event in enumerate(events):
        if event.end_ms > event.start_ms:
            continue
        next_start = None
        for later in events[index + 1 :]:
            if later.start_ms > event.start_ms:
                next_start = later.start_ms
                break
        event.end_ms = (
            next_start if next_start is not None else event.start_ms + 3000
        )


def _read_mkv_text_tracks(
    path: Path,
    should_cancel: Callable[[], bool] | None = None,
) -> list[RawSubtitleTrack]:
    def cancelled() -> bool:
        return should_cancel is not None and should_cancel()

    if cancelled():
        return []
    info = mkv.read_info(path)
    if not info.ok or cancelled():
        return []
    subtitle_tracks = [track for track in info.tracks if track.is_subtitle]
    if not subtitle_tracks:
        return []

    raws: list[RawSubtitleTrack] = []
    states: dict[int, RawSubtitleTrack] = {}
    for track in subtitle_tracks:
        codec = track.codec.strip()
        kind = _TEXT_KINDS.get(codec.upper(), "") or _IMAGE_KINDS.get(codec.upper(), "")
        raw = RawSubtitleTrack(
            number=int(track.number),
            codec=codec,
            kind=kind,
            name=str(track.name or "").strip(),
            language=track.lang_label if track.language else "",
            default=bool(track.default),
            forced=bool(track.forced),
        )
        if not kind:
            label = track.codec_label or codec or "未知"
            raw.error = f"暂不支持显示该内嵌字幕编码（{label}）"
        elif not track.enabled:
            raw.error = "内嵌字幕轨未启用"
        else:
            states[raw.number] = raw
        raws.append(raw)

    if states:
        try:
            with path.open("rb") as handle:
                total = os.fstat(handle.fileno()).st_size
                if total <= 0:
                    return raws
                buf = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
                try:
                    pos = 0
                    seg_start = seg_end = 0
                    while pos < total:
                        eid, size, content, after = _element(buf, pos)
                        if eid is None:
                            break
                        if eid == ID_SEGMENT:
                            seg_start = content
                            seg_end = after if after is not None else total
                            break
                        if after is None:
                            break
                        pos = after
                    if seg_end > seg_start:
                        pos = seg_start
                        while pos < seg_end:
                            if cancelled():
                                return raws
                            eid, size, content, after = _element(buf, pos)
                            if eid is None or size is None or after is None:
                                break
                            if eid == ID_CLUSTER:
                                _scan_cluster(buf, content, after, states)
                            pos = after
                finally:
                    buf.close()
        except (OSError, ValueError):
            for raw in states.values():
                if not raw.events and not raw.image_blocks:
                    raw.error = "读取内嵌字幕失败"

    if cancelled():
        return raws
    for raw in raws:
        if raw.error:
            continue
        if raw.kind == "pgs":
            if not raw.image_blocks:
                raw.error = "内嵌 PGS 字幕里没有可显示的画面。"
            continue
        if not raw.events:
            raw.error = "内嵌字幕里没有可显示的文本。"
        else:
            _resolve_events(raw)
    return raws


def read_subtitles(
    video_path: str | os.PathLike[str],
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> list[RawSubtitleTrack]:
    """读取视频文件的内嵌字幕轨（文本 + PGS 图形）；其他容器暂返回空列表。

    ``should_cancel`` 供后台扫描使用：切集 / 关闭播放器时返回 True 即可尽早
    停止遍历大文件，避免继续占用机械硬盘带宽。
    """
    path = Path(video_path)
    if path.suffix.lower() not in (".mkv", ".webm"):
        return []
    try:
        return _read_mkv_text_tracks(path, should_cancel)
    except Exception:  # noqa: BLE001 - 坏容器不能把播放器带崩
        return []
