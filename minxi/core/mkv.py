"""Matroska（MKV / WebM）容器解析：只读出轨道表，判断里面有没有内嵌字幕。

**为什么不调用 ffprobe**：这个工具的内核是零依赖的，装不装 ffmpeg 都得能用。
MKV 的文件结构是 EBML——每个元素都以「ID + 长度」开头，只要顺着这些头往下走
就能拿到轨道表；真正的音视频数据都装在 Cluster 里，按长度直接 seek 跳过，
所以 1 GB 的片子实际只读头部几百 KB，几百集的目录也是秒级。

**只做一件事**：读出轨道（TrackEntry）的类型、编码、语言、名称和旗标。
不解析时长、章节、附件——字幕检查用不上，少解析一点就少一处出错的地方。
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import lang

# ------------------------------------------------------------------ EBML 元素

ID_EBML = 0x1A45DFA3
ID_SEGMENT = 0x18538067
ID_TRACKS = 0x1654AE6B
ID_TRACK_ENTRY = 0xAE
ID_CLUSTER = 0x1F43B675

# TrackEntry 里关心的字段
ID_TRACK_NUMBER = 0xD7
ID_TRACK_TYPE = 0x83
ID_CODEC_ID = 0x86
ID_TRACK_NAME = 0x536E
ID_LANGUAGE = 0x22B59C
ID_LANGUAGE_IETF = 0x22B59D
ID_CODEC_PRIVATE = 0x63A2
ID_FLAG_DEFAULT = 0x88
ID_FLAG_FORCED = 0x55AA
ID_FLAG_ENABLED = 0xB9
# 轨道加密：ContentEncodings(0x6D80) → ContentEncoding(0x6240) → ContentEncryption(0x5035)
ID_CONTENT_ENCODINGS = 0x6D80
ID_CONTENT_ENCODING = 0x6240
ID_CONTENT_ENCRYPTION = 0x5035

_ENTRY_TEXT_FIELDS = {
    ID_CODEC_ID, ID_TRACK_NAME, ID_LANGUAGE, ID_LANGUAGE_IETF,
}
_ENTRY_UINT_FIELDS = {
    ID_TRACK_NUMBER, ID_TRACK_TYPE, ID_FLAG_DEFAULT, ID_FLAG_FORCED, ID_FLAG_ENABLED,
}
# CodecPrivate 上限：ASS 样式表 / 字体子集等偶尔有几 KB，给 2 MB 防损坏文件吃内存
_MAX_CODEC_PRIVATE = 2 * 1024 * 1024

TRACK_VIDEO = 1
TRACK_AUDIO = 2
TRACK_SUBTITLE = 17

# 容器里的字幕编码 → 人看的格式名
_CODEC_LABELS = {
    "S_TEXT/UTF8": "SRT",
    "S_TEXT/ASCII": "SRT",
    "S_TEXT/ASS": "ASS",
    "S_TEXT/SSA": "SSA",
    "S_TEXT/WEBVTT": "WebVTT",
    "S_TEXT/USF": "USF",
    "S_HDMV/PGS": "PGS",
    "S_HDMV/TEXTST": "TextST",
    "S_VOBSUB": "VobSub",
    "S_VOBSUB/ZLIB": "VobSub",
    "S_DVBSUB": "DVB",
    "S_KATE": "Kate",
}

# 表格里用的短语言名。完整的「日语 / 中文」在 lang.py 里，这里只求紧凑。
_LANG_SHORT = {
    "zh": "中", "ja": "日", "en": "英", "ko": "韩",
    "fr": "法", "de": "德", "es": "西", "pt": "葡", "it": "意", "ru": "俄",
    "th": "泰", "ar": "阿", "vi": "越", "id": "印尼", "ms": "马来",
}


def short_lang(code: str) -> str:
    """语言代码 → 单字标签（中文/日语/英语 → 中/日/英），认不出来就用全名。"""
    return _LANG_SHORT.get(code.strip().lower(), lang.label(code))


def _vint_length(first: int) -> int:
    """EBML 变长整数用前导 0 的个数表示长度：0x83 → 1 字节，0x40 01 → 2 字节。"""
    for length in range(1, 9):
        if first & (0x80 >> (length - 1)):
            return length
    return 0


def _read_header(f) -> tuple[int, int | None, int] | None:
    """读一个元素的头，返回 (ID, 内容长度, 内容起点)。

    长度未知（全 1）时返回 None，调用方据此决定能不能跳过；读不到完整头
    （文件结束或数据残破）也返回 None，扫描就此停下，不抛异常。
    """
    start = f.tell()
    blob = f.read(12)  # ID 最长 4 字节 + 长度最长 8 字节
    if not blob:
        return None

    id_len = _vint_length(blob[0])
    if id_len == 0 or id_len > 4 or len(blob) < id_len + 1:
        return None
    element_id = int.from_bytes(blob[:id_len], "big")

    size_first = blob[id_len]
    size_len = _vint_length(size_first)
    if size_len == 0 or len(blob) < id_len + size_len:
        return None

    value = size_first & (0xFF >> size_len)
    for index in range(1, size_len):
        value = (value << 8) | blob[id_len + index]

    content = start + id_len + size_len
    unknown = value == (1 << (7 * size_len)) - 1
    return element_id, (None if unknown else value), content


def _uint(raw: bytes) -> int:
    return int.from_bytes(raw, "big") if raw else 0


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").rstrip("\x00").strip()


@dataclass(frozen=True)
class Track:
    """一条轨道。language 保留容器里的原样写法（ISO 639-2 或 BCP 47）。"""

    number: int = 0
    type: int = 0
    codec: str = ""
    name: str = ""
    language: str = ""
    default: bool = False
    forced: bool = False
    enabled: bool = True
    # 轨道带 ContentEncryption（加密字幕无法提取，工具会跳过并说明）
    encrypted: bool = False
    # CodecPrivate 原始字节（读取播放器内嵌字幕时要用；不参与 repr / 比较）
    codec_private: bytes = field(default=b"", repr=False, compare=False)

    @property
    def is_subtitle(self) -> bool:
        return self.type == TRACK_SUBTITLE

    @property
    def is_audio(self) -> bool:
        return self.type == TRACK_AUDIO

    @property
    def is_video(self) -> bool:
        return self.type == TRACK_VIDEO

    @property
    def codec_label(self) -> str:
        code = self.codec.strip()
        if code in _CODEC_LABELS:
            return _CODEC_LABELS[code]
        if code.upper().startswith("S_TEXT/"):
            return code.split("/", 1)[1]
        return code or "未知编码"

    @property
    def lang_code(self) -> str:
        """归一成两位语言代码；认不出来的原样返回小写。"""
        text = self.language.strip().lower()
        if not text:
            return ""
        found = lang.token_of(text) or lang.token_of(text.split("-")[0])
        return found[0] if found else text

    @property
    def lang_label(self) -> str:
        code = self.lang_code
        if not code or code in {"und", "undetermined", "unknown"}:
            return "未标注"
        return short_lang(code)

    def describe(self) -> str:
        bits = [self.lang_label, self.codec_label]
        if self.name:
            bits.append(self.name)
        if self.forced:
            bits.append("强制")
        return "·".join(bits)


@dataclass
class MkvInfo:
    """一个 MKV 的轨道全貌。error 非空表示没读成，此时 tracks 为空。"""

    path: Path
    tracks: list[Track] = field(default_factory=list)
    error: str = ""
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def subtitles(self) -> list[Track]:
        return [track for track in self.tracks if track.is_subtitle]

    @property
    def audios(self) -> list[Track]:
        return [track for track in self.tracks if track.is_audio]

    @property
    def videos(self) -> list[Track]:
        return [track for track in self.tracks if track.is_video]

    @property
    def has_subtitle(self) -> bool:
        return bool(self.subtitles)

    def subtitle_summary(self) -> str:
        """表格里「内嵌字幕」那一列：``2 轨 · 中/日``。"""
        subs = self.subtitles
        if not subs:
            return "无"
        langs = []
        for track in subs:
            label = track.lang_label
            if label not in langs:
                langs.append(label)
        return f"{len(subs)} 轨 · {'/'.join(langs)}"

    def describe_tracks(self) -> str:
        """多行明细，给 tooltip 用。"""
        lines = []
        for track in self.tracks:
            kind = {TRACK_VIDEO: "视频", TRACK_AUDIO: "音频", TRACK_SUBTITLE: "字幕"}.get(
                track.type, f"类型{track.type}"
            )
            bits = [kind, track.codec_label or "—"]
            if track.language:
                bits.append(f"{track.language}({track.lang_label})")
            if track.name:
                bits.append(track.name)
            if track.forced:
                bits.append("强制")
            if not track.default:
                bits.append("非默认")
            if not track.enabled:
                bits.append("未启用")
            if track.encrypted:
                bits.append("已加密")
            lines.append(" ".join(bits))
        return "\n".join(lines)


def _raw_has_encryption(blob: bytes) -> bool:
    """在 ContentEncodings 的原始字节里递归找 ContentEncryption 元素。"""
    stream = io.BytesIO(blob)
    size_total = len(blob)
    while stream.tell() < size_total:
        header = _read_header(stream)
        if header is None:
            break
        element_id, size, content = header
        if element_id == ID_CONTENT_ENCRYPTION:
            return True
        if size is None:
            break
        if element_id in (ID_CONTENT_ENCODINGS, ID_CONTENT_ENCODING):
            stream.seek(content)
            if _raw_has_encryption(stream.read(size)):
                return True
        stream.seek(content + size)
    return False


def _parse_entry(f, end: int | None) -> Track:
    """读一个 TrackEntry 的直接子元素。嵌套的 Video/Audio 结构按长度跳过。"""
    texts: dict[int, str] = {}
    numbers: dict[int, int] = {}
    private = b""
    encrypted = False

    while True:
        if end is not None and f.tell() >= end:
            break
        header = _read_header(f)
        if header is None:
            break
        element_id, size, content = header
        if size is None:
            break  # TrackEntry 内部不该出现未知长度元素，放弃这一条
        if element_id in _ENTRY_TEXT_FIELDS:
            # 长度上限是防「损坏文件报了个天文数字」把内存吃光。
            # 轨道名、语言这些字段正常都只有几十字节。
            if size <= 4096:
                f.seek(content)
                texts[element_id] = _text(f.read(size))
        elif element_id in _ENTRY_UINT_FIELDS:
            if size <= 8:
                f.seek(content)
                numbers[element_id] = _uint(f.read(size))
        elif element_id == ID_CODEC_PRIVATE:
            if 0 < size <= _MAX_CODEC_PRIVATE:
                f.seek(content)
                private = f.read(size)
        elif element_id == ID_CONTENT_ENCODINGS:
            if 0 < size <= _MAX_CODEC_PRIVATE:
                f.seek(content)
                encrypted = encrypted or _raw_has_encryption(f.read(size))
        f.seek(content + size)

    return Track(
        number=numbers.get(ID_TRACK_NUMBER, 0),
        type=numbers.get(ID_TRACK_TYPE, 0),
        codec=texts.get(ID_CODEC_ID, ""),
        name=texts.get(ID_TRACK_NAME, ""),
        # BCP 47 更精确（zh-Hant 这类），有就优先
        language=texts.get(ID_LANGUAGE_IETF) or texts.get(ID_LANGUAGE, ""),
        default=bool(numbers.get(ID_FLAG_DEFAULT, 1)),
        forced=bool(numbers.get(ID_FLAG_FORCED, 0)),
        enabled=bool(numbers.get(ID_FLAG_ENABLED, 1)),
        encrypted=encrypted,
        codec_private=private,
    )


def _parse_tracks(f, end: int | None) -> list[Track]:
    tracks: list[Track] = []
    while True:
        if end is not None and f.tell() >= end:
            break
        header = _read_header(f)
        if header is None:
            break
        element_id, size, content = header
        if element_id != ID_TRACK_ENTRY:
            if size is None:
                break
            f.seek(content + size)
            continue
        entry_end = None if size is None else content + size
        f.seek(content)
        tracks.append(_parse_entry(f, entry_end))
        if entry_end is not None:
            f.seek(entry_end)
    return tracks


def _scan_segment(f, total: int) -> tuple[list[Track], str]:
    """从文件头走到轨道表。Segment 本身可能嵌套（分段 MKV），所以见到就进。"""
    while True:
        if f.tell() >= total:
            return [], "文件里没有轨道表"
        header = _read_header(f)
        if header is None:
            return [], "文件结构不完整，未读到轨道表"
        element_id, size, content = header

        if element_id == ID_SEGMENT:
            f.seek(content)  # 未知长度的 Segment 不能跳过，直接进去
            continue

        if element_id == ID_TRACKS:
            end = None if size is None else min(content + size, total)
            f.seek(content)
            return _parse_tracks(f, end), ""

        if size is None:
            # 流式写出的 Cluster 没有长度，往后无法定位下一个元素
            return [], "遇到未知长度元素，未能读到轨道表"

        f.seek(content + size)
        if content + size <= content:
            return [], "元素长度异常"


def read_info(path: str | Path) -> MkvInfo:
    """读一个 MKV 的轨道表。任何异常都收进 MkvInfo.error，不向上抛。"""
    file_path = Path(path)
    info = MkvInfo(path=file_path)
    try:
        with file_path.open("rb") as handle:
            total = os.fstat(handle.fileno()).st_size
            if handle.read(4) != b"\x1a\x45\xdf\xa3":
                info.error = "不是 Matroska 容器"
                return info
            handle.seek(0)
            tracks, note = _scan_segment(handle, total)
    except OSError as exc:
        info.error = f"读取失败：{exc.strerror or exc}"
        return info

    info.tracks = tracks
    info.note = note
    if note and not tracks:
        info.error = note
    return info


def has_embedded_subtitle(path: str | Path) -> bool:
    """只有一个问题要回答时的快捷方式。"""
    return read_info(path).has_subtitle
