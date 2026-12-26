"""内置视频播放器的外挂字幕：查找同名字幕、解析成统一时间轴、按播放位置取词。

只依赖标准库与已有的 ``ass`` / ``srt`` 解析器，不碰 Qt，方便命令行与单元测试直接使用。

匹配规则与字幕检查 / 动漫管理保持一致：视频同目录下，字幕文件名主干与视频名相同，
或是「视频名 + 分隔符 + 语言标记」（如 ``video.sc.ass`` / ``video.chs.srt``）。
同名有多个时优先简体中文标记，其次无标记，再繁体、其他语言；同语言优先 ASS/SSA。
"""

from __future__ import annotations

import bisect
import html
import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import embed
from .ass import AssFile
from .srt import SubtitleFile

VIDEO_EXTS: tuple[str, ...] = (".mp4", ".mkv")
SUBTITLE_EXTS: tuple[str, ...] = (".ass", ".ssa", ".srt", ".vtt", ".sup")

# ASS 里 `0:00:01.23`（百分之一秒，位数不定）
_ASS_TIME = re.compile(r"^\s*(\d+):(\d{2}):(\d{2})[.,](\d+)\s*$")
# ASS 覆盖标签 {...}；里面可能带 \p1 矢量绘图、\pos / \move 坐标
_ASS_TAG = re.compile(r"\{([^}]*)\}")
_ASS_DRAWING = re.compile(r"\\p(\d+)")
_ASS_POS = re.compile(
    r"\\(?:pos|move)\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)"
)
# 注音 / 振假名样式在纯文本叠层里没法排在汉字上方，单独成行只会像杂字
_RUBY_STYLE = re.compile(
    r"furigana|ruby|rubi|注音|假名|振り仮名|ふりがな", re.IGNORECASE
)
# 同一行卡拉 OK 逐字事件允许的 y 抖动（像素）
_ROW_MERGE_TOLERANCE = 10.0
# SRT / VTT 常见的内联标签 <i> <font ...> <c.xxx> 等
_PLAIN_TAG = re.compile(r"<[^>]+>")
_TOKEN_SPLIT = re.compile(r"[._\-\s]+")

_SIMPLIFIED_TAGS = frozenset(
    {"sc", "chs", "zh-cn", "zh-hans", "zhcn", "gb", "简", "简体", "简中", "简体中文"}
)
_TRADITIONAL_TAGS = frozenset(
    {"tc", "cht", "zh-tw", "zh-hk", "zh-hant", "zhhk", "繁", "繁體", "繁体", "繁體中文"}
)
_EXT_RANK = {".ass": 0, ".ssa": 1, ".srt": 2, ".vtt": 3, ".sup": 4}


@dataclass(frozen=True)
class SubtitleCue:
    """一条字幕：毫秒时间轴 + 已去掉样式标签的纯文本。

    ASS 里带 ``\\pos`` / ``\\move`` 的歌词或字幕会额外记录 ``style`` / ``x`` /
    ``row``（纵向坐标），叠加时把同一行的逐字事件按 x 拼回一行文字。
    """

    start_ms: int
    end_ms: int
    text: str
    style: str = ""
    x: float | None = None
    row: float | None = None


@dataclass(frozen=True)
class ImageLayer:
    """PGS 图形字幕里的一个对象：屏幕绝对坐标 + 尺寸 + zlib 压缩的 RLE 像素数据。"""

    x: int
    y: int
    width: int
    height: int
    rle: bytes


@dataclass(frozen=True)
class ImageCue:
    """一条图形字幕画面（PGS / SUP）：在 ``[start_ms, end_ms)`` 内显示。

    ``x/y/width/height`` 是相对视频原始分辨率（``video_width × video_height``）的
    画面包围盒；像素按需用 ``decode_image_cue()`` 解码成 RGBA。
    """

    start_ms: int
    end_ms: int
    x: int
    y: int
    width: int
    height: int
    video_width: int
    video_height: int
    palette: bytes
    layers: tuple[ImageLayer, ...] = ()


@dataclass
class SubtitleTrack:
    """一份已解析的字幕轨道。解析失败时 ``cues`` / ``image_cues`` 为空、``error`` 给出原因。

    ``embedded=True`` 表示来自视频容器内嵌轨（MKV ``S_TEXT/ASS`` 等），
    ``label`` 是字幕菜单里显示的名字（内嵌轨如「内嵌 #3 SC」，外挂轨用文件名）。
    文本字幕放在 ``cues``，PGS 图形字幕（``.sup``）放在 ``image_cues``。
    """

    path: Path
    kind: str = ""
    cues: list[SubtitleCue] = field(default_factory=list)
    image_cues: list[ImageCue] = field(default_factory=list)
    error: str = ""
    label: str = ""
    embedded: bool = False
    track_number: int = 0
    default: bool = False
    forced: bool = False
    language: str = ""
    name: str = ""
    _starts: list[int] = field(default_factory=list, init=False, repr=False)
    _max_span: int = field(default=0, init=False, repr=False)
    _image_starts: list[int] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self.cues.sort(key=lambda cue: (cue.start_ms, cue.end_ms))
        self._starts = [cue.start_ms for cue in self.cues]
        self._max_span = max(
            (max(0, cue.end_ms - cue.start_ms) for cue in self.cues), default=0
        )
        self.image_cues.sort(key=lambda cue: (cue.start_ms, cue.end_ms))
        self._image_starts = [cue.start_ms for cue in self.image_cues]

    @property
    def ok(self) -> bool:
        return not self.error and (bool(self.cues) or bool(self.image_cues))

    @property
    def cue_count(self) -> int:
        return len(self.cues) + len(self.image_cues)

    @property
    def has_images(self) -> bool:
        return bool(self.image_cues)

    def image_at(self, position_ms: int) -> ImageCue | None:
        """当前播放位置应显示的图形字幕画面；没有则返回 ``None``。"""
        if not self.image_cues:
            return None
        pos = int(position_ms)
        if pos < self._image_starts[0]:
            return None
        index = bisect.bisect_right(self._image_starts, pos) - 1
        if index < 0:
            return None
        cue = self.image_cues[index]
        if cue.start_ms <= pos < cue.end_ms:
            return cue
        return None

    @property
    def display_name(self) -> str:
        return self.label or self.path.name

    def text_at(self, position_ms: int) -> str:
        """当前播放位置应显示的字幕文本；没有则返回空字符串。"""
        if not self.cues:
            return ""
        pos = int(position_ms)
        if pos < self._starts[0]:
            return ""
        index = bisect.bisect_right(self._starts, pos) - 1
        if index < 0:
            return ""
        lower = pos - self._max_span
        active: list[SubtitleCue] = []
        for cursor in range(index, -1, -1):
            cue = self.cues[cursor]
            if cue.start_ms < lower:
                break
            if cue.start_ms <= pos < cue.end_ms:
                active.append(cue)
        if not active:
            return ""
        active.reverse()
        return _compose_active(active)


def _compose_active(active: list[SubtitleCue]) -> str:
    """把同一时刻生效的字幕排成几行。

    - 普通字幕（无坐标）：按时间顺序每条一行，保持原有行为；
    - 带 ``\\pos`` 的逐字歌词 / 分列字幕（如 B 站式 OP 特效字幕）：同一纵向位置的
      碎片按 x 从左到右拼回一行，避免每个字各占一行；纵向按位置排序；
    - 行与行之间先按最早开始时间排，同一时间再按纵向坐标（上 → 下）。
    """
    blocks: list[tuple[tuple[int, float], str]] = []
    positioned: list[SubtitleCue] = []
    for order, cue in enumerate(active):
        text = (cue.text or "").strip()
        if not text:
            continue
        if cue.row is None or cue.x is None:
            # 无坐标字幕：保留每条一行；排序键先看开始时间，再看原始叠放顺序
            blocks.append(((int(cue.start_ms), 1e6 + order), text))
        else:
            positioned.append(cue)

    clusters: list[list[SubtitleCue]] = []
    for cue in sorted(
        positioned,
        key=lambda item: (
            item.row if item.row is not None else 0.0,
            item.x if item.x is not None else 0.0,
            item.start_ms,
        ),
    ):
        row = cue.row if cue.row is not None else 0.0
        if clusters:
            last = clusters[-1]
            last_row = sum((c.row if c.row is not None else 0.0) for c in last) / len(last)
            if abs(row - last_row) <= _ROW_MERGE_TOLERANCE:
                last.append(cue)
                continue
        clusters.append([cue])

    for cluster in clusters:
        cluster.sort(
            key=lambda item: (
                item.x if item.x is not None else 0.0,
                item.start_ms,
            )
        )
        single = len(cluster) == 1
        pieces: list[str] = []
        prev_text = ""
        prev_x: float | None = None
        for cue in cluster:
            part = cue.text if single else cue.text.replace("\n", " ").strip()
            part = part.strip()
            if not part:
                continue
            x = cue.x if cue.x is not None else 0.0
            # 同一行里不同图层重复写了同一个字（描边 / 阴影层）时不要叠成两遍
            if prev_x is not None and part == prev_text and abs(x - prev_x) <= 8.0:
                continue
            pieces.append(part)
            prev_text = part
            prev_x = x
        merged = "".join(pieces).strip()
        if not merged:
            continue
        start = min(int(cue.start_ms) for cue in cluster)
        avg_row = sum((c.row if c.row is not None else 0.0) for c in cluster) / len(cluster)
        blocks.append(((start, avg_row), merged))

    blocks.sort(key=lambda item: item[0])
    seen: list[str] = []
    for _key, text in blocks:
        if text not in seen:
            seen.append(text)
    return "\n".join(seen)


def _ass_position(raw: str) -> tuple[float | None, float | None]:
    """取 ASS 事件第一个 ``\\pos(x,y)`` 或 ``\\move(x1,y1,...)`` 的坐标。"""
    match = _ASS_POS.search(raw or "")
    if not match:
        return None, None
    return float(match.group(1)), float(match.group(2))


def _strip_ass_drawings(raw: str) -> str:
    """去掉覆盖标签，并丢弃 ``\\p1`` 等矢量绘图段的坐标命令文字。

    ASS 的标题特效 / 歌词底框会写 ``{\\p1}m 0 0 l 100 0 ...``，这些 m / l 坐标
    不是字幕文字；带 ``\\p0`` 的部分切回普通文字后照常保留。
    """
    raw = raw or ""
    pieces: list[str] = []
    drawing = 0
    pos = 0
    for match in _ASS_TAG.finditer(raw):
        if drawing == 0:
            pieces.append(raw[pos : match.start()])
        for mark in _ASS_DRAWING.finditer(match.group(1)):
            drawing = int(mark.group(1))
        pos = match.end()
    if drawing == 0:
        pieces.append(raw[pos:])
    return "".join(pieces)


def _ass_time_ms(value: str) -> int:
    match = _ASS_TIME.match(value or "")
    if not match:
        return 0
    hour, minute, second, frac = match.groups()
    millis = int(frac.ljust(3, "0")[:3])
    return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 1000 + millis


def _clean_ass_text(raw: str) -> str:
    text = _strip_ass_drawings(raw)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _clean_plain_text(raw: str) -> str:
    text = _PLAIN_TAG.sub("", raw or "")
    text = html.unescape(text)
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    return "\n".join(line for line in lines if line).strip()


# ------------------------------------------------------------------ PGS / SUP 图形字幕


def _decode_rle(data: bytes, width: int, height: int) -> bytes:
    """解 PGS 的 RLE 像素索引流：输出 ``width × height`` 的 0..255 调色板索引。"""
    total = width * height
    if total <= 0:
        return b""
    out = bytearray(total)
    pos = 0
    end = len(data)
    cur = 0
    col = 0
    while pos < end and cur < total:
        color = data[pos]
        pos += 1
        if color != 0:
            out[cur] = color
            cur += 1
            col += 1
            continue
        if pos >= end:
            break
        flag = data[pos]
        pos += 1
        if flag == 0:
            # 行结束：本行不足 width 的剩余像素补 0，再进入下一行。
            # 注意不能用 cur % width 判断行内位置：本行刚好写满时 col == width，
            # EOL 不应再补一整行空白。
            if col < width:
                pad = min(width - col, total - cur)
                cur += pad
            col = 0
            continue
        top = flag & 0xC0
        if top == 0x00:
            run = flag & 0x3F
            color = 0
        elif top == 0x40:
            if pos >= end:
                break
            run = ((flag & 0x3F) << 8) | data[pos]
            pos += 1
            color = 0
        elif top == 0x80:
            if pos >= end:
                break
            run = flag & 0x3F
            color = data[pos]
            pos += 1
        else:
            if pos + 1 >= end:
                break
            run = ((flag & 0x3F) << 8) | data[pos]
            pos += 1
            color = data[pos]
            pos += 1
        if run <= 0:
            continue
        if cur + run > total:
            run = total - cur
        out[cur : cur + run] = bytes((color,)) * run
        cur += run
        col += run
    return bytes(out)


def _indices_to_rgba(indices: bytes, palette: bytes) -> bytes:
    """调色板索引 → RGBA8888 字节（用 bytes.translate 做四通道映射，避免逐像素循环）。"""
    count = len(indices)
    if count <= 0:
        return b""
    table = palette if len(palette) >= 1024 else bytes(palette).ljust(1024, b"\x00")
    out = bytearray(count * 4)
    out[0::4] = indices.translate(table[0::4])
    out[1::4] = indices.translate(table[1::4])
    out[2::4] = indices.translate(table[2::4])
    out[3::4] = indices.translate(table[3::4])
    return bytes(out)


def _pgs_palette_color(y: int, cr: int, cb: int, alpha: int, *, hd: bool) -> bytes:
    """PGS 调色板条目（YCrCb + Alpha，limited range）→ RGBA 四字节。"""
    yv = max(0, int(y) - 16)
    crv = int(cr) - 128
    cbv = int(cb) - 128
    if hd:
        r = (298 * yv + 459 * crv + 128) >> 8
        g = (298 * yv - 55 * cbv - 136 * crv + 128) >> 8
        b = (298 * yv + 541 * cbv + 128) >> 8
    else:
        r = (298 * yv + 409 * crv + 128) >> 8
        g = (298 * yv - 100 * cbv - 208 * crv + 128) >> 8
        b = (298 * yv + 516 * cbv + 128) >> 8
    clamp = lambda value: 0 if value < 0 else (255 if value > 255 else value)  # noqa: E731
    return bytes((clamp(r), clamp(g), clamp(b), max(0, min(255, int(alpha)))))


# PGS 段类型（PCS / PDS / ODS / WDS / END），MKV 内嵌块与 .sup 通用。
_PGS_SEGMENT_TYPES = frozenset({0x14, 0x15, 0x16, 0x17, 0x80})


def read_sup_cues(path: Path | str) -> list[ImageCue]:
    """解析 PGS / SUP 图形字幕为按时间排列的 ``ImageCue``（像素按需延迟解码）。

    支持 ``PG + PTS + DTS + 段类型 + 段长 + 数据`` 封装的 SUP（本工具提取输出与
    常见 .sup 均为此格式），处理 PCS / WDS / PDS / ODS（含分片）/ END 与 epoch 重置。
    任何结构问题抛 ``ValueError``，由 ``load_track`` 收敛成错误提示。
    """
    target = Path(path)
    image_cues: list[ImageCue] = []
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise ValueError(f"读取 SUP 失败：{exc}") from exc
    if len(data) < 13:
        raise ValueError("SUP 文件为空或过短")
    with memoryview(data) as view:
        image_cues = _parse_sup_view(view)
    return image_cues


def read_embedded_pgs_cues(
    blocks: list[tuple[int, int | None, bytes]],
) -> list[ImageCue]:
    """把 MKV 内嵌 PGS 块解析成 ``ImageCue``，复用 ``.sup`` 的段解析器。

    Matroska 的 PGS 块里通常是 zlib 压缩的 PGS 段序列（``段类型 + 段长 + 数据``），
    没有 SUP 的 ``PG + PTS + DTS`` 包头，时间戳只在块头里。这里为每个块补上
    90 kHz 时间戳、封装成内存中的 SUP 字节流，再交给 ``_parse_sup_view`` 统一解析
    PCS / WDS / PDS / ODS / END、调色板与对象分片，保证内嵌轨道与外挂 ``.sup``
    走完全相同的解码与渲染路径。任何结构问题抛 ``ValueError``，由调用方收敛。
    """
    packed = bytearray()
    for start_ms, _duration_ms, payload in blocks:
        if not payload:
            continue
        try:
            raw = zlib.decompress(bytes(payload))
        except zlib.error:
            raw = bytes(payload)  # 未压缩的 PGS 段序列
        pts = max(0, int(start_ms)) * 90  # 毫秒 → 90 kHz
        if pts > 0xFFFFFFFF:
            pts = 0xFFFFFFFF
        stamp = pts.to_bytes(4, "big")
        pos = 0
        while pos < len(raw):
            if pos + 3 > len(raw):
                break
            seg_type = raw[pos]
            seg_size = int.from_bytes(raw[pos + 1 : pos + 3], "big")
            end = pos + 3 + seg_size
            if seg_type not in _PGS_SEGMENT_TYPES or end > len(raw):
                break
            packed += b"PG" + stamp + stamp + raw[pos:end]
            pos = end
    if not packed:
        return []
    with memoryview(bytes(packed)) as view:
        return _parse_sup_view(view)


def _parse_sup_view(view: memoryview) -> list[ImageCue]:
    total = len(view)
    pos = 0
    objects: dict[int, tuple[int, int, bytes]] = {}  # id -> (w, h, zlib RLE)
    palettes: dict[int, bytearray] = {}
    partial: dict[int, dict] = {}
    pcs: dict | None = None
    frames: list[tuple[int, dict | None]] = []
    hd = True
    video_w = video_h = 0

    while pos + 13 <= total:
        if view[pos : pos + 2].tobytes() != b"PG":
            raise ValueError("SUP 结构异常：缺少 PG 包头")
        pts = int.from_bytes(view[pos + 2 : pos + 6], "big", signed=False)
        seg_type = view[pos + 10]
        seg_size = int.from_bytes(view[pos + 11 : pos + 13], "big", signed=False)
        start = pos + 13
        end = start + seg_size
        if end > total:
            raise ValueError("SUP 段数据不完整")
        payload = view[start:end]
        pos = end

        if seg_type == 0x16:  # PCS
            if len(payload) < 11:
                raise ValueError("PCS 段不完整")
            pw = int.from_bytes(payload[0:2], "big")
            ph = int.from_bytes(payload[2:4], "big")
            state = payload[7]
            palette_id = payload[9]
            count = payload[10]
            refs: list[tuple[int, int, int]] = []
            off = 11
            for _ in range(count):
                if off + 8 > len(payload):
                    raise ValueError("PCS 对象引用不完整")
                oid = int.from_bytes(payload[off : off + 2], "big")
                flags = payload[off + 3]
                x = int.from_bytes(payload[off + 4 : off + 6], "big")
                y = int.from_bytes(payload[off + 6 : off + 8], "big")
                off += 8
                if flags & 0x80:
                    off += 8  # 裁剪字段：解析时跳过，按未裁剪显示
                refs.append((oid, x, y))
            if pw > 0 and ph > 0:
                video_w, video_h = pw, ph
                hd = ph > 576
            if state == 0x80:  # epoch start：清空旧对象 / 调色板
                objects.clear()
                palettes.clear()
                partial.clear()
            pcs = {
                "pts": pts,
                "palette_id": palette_id,
                "objects": refs,
                "video_w": video_w,
                "video_h": video_h,
            }
        elif seg_type == 0x17:  # WDS（窗口定义，坐标取 PCS 对象绝对坐标）
            continue
        elif seg_type == 0x14:  # PDS
            if len(payload) < 2:
                continue
            palette_id = payload[0]
            palette = palettes.setdefault(palette_id, bytearray(1024))
            off = 2
            while off + 5 <= len(payload):
                index = payload[off]
                y, cr, cb, alpha = payload[off + 1 : off + 5]
                rgba = _pgs_palette_color(y, cr, cb, alpha, hd=hd)
                palette[index * 4 : index * 4 + 4] = rgba
                off += 5
        elif seg_type == 0x15:  # ODS（可能被拆成首片 + 若干续片）
            if len(payload) < 4:
                continue
            oid = int.from_bytes(payload[0:2], "big")
            seq = payload[3]
            if seq & 0x80:
                # 首片：4 字节对象头 + 3 字节总长度（含宽高）+ 宽 2 + 高 2 + 首批 RLE
                if len(payload) < 11:
                    continue
                total_len = int.from_bytes(payload[4:7], "big")
                rle_total = max(0, total_len - 4)
                ow = int.from_bytes(payload[7:9], "big")
                oh = int.from_bytes(payload[9:11], "big")
                chunk = bytes(payload[11:])
                partial[oid] = {
                    "w": ow,
                    "h": oh,
                    "buf": bytearray(chunk),
                    "remain": rle_total - len(chunk),
                }
            elif oid in partial:
                # 续片：4 字节对象头后直接是后续 RLE（没有长度 / 宽高字段）
                chunk = bytes(payload[4:])
                item = partial[oid]
                item["buf"].extend(chunk)
                item["remain"] -= len(chunk)
            if oid in partial and partial[oid]["remain"] <= 0:
                item = partial.pop(oid)
                objects[oid] = (
                    int(item["w"]),
                    int(item["h"]),
                    zlib.compress(bytes(item["buf"]), 1),
                )
        elif seg_type == 0x80:  # END：结束一个显示集
            if pcs is not None:
                pts_ms = (int(pcs["pts"]) + 45) // 90
                refs = pcs["objects"]
                if not refs:
                    frames.append((pts_ms, None))
                else:
                    palette = palettes.get(pcs["palette_id"]) or palettes.get(0)
                    layers: list[ImageLayer] = []
                    for oid, x, y in refs:
                        obj = objects.get(oid)
                        if obj is None:
                            continue
                        ow, oh, rle = obj
                        if ow <= 0 or oh <= 0:
                            continue
                        layers.append(ImageLayer(x=x, y=y, width=ow, height=oh, rle=rle))
                    if layers and palette is not None:
                        x0 = min(layer.x for layer in layers)
                        y0 = min(layer.y for layer in layers)
                        x1 = max(layer.x + layer.width for layer in layers)
                        y1 = max(layer.y + layer.height for layer in layers)
                        if x1 > x0 and y1 > y0:
                            frames.append(
                                (
                                    pts_ms,
                                    {
                                        "x": x0,
                                        "y": y0,
                                        "width": x1 - x0,
                                        "height": y1 - y0,
                                        "video_width": int(pcs["video_w"]),
                                        "video_height": int(pcs["video_h"]),
                                        "palette": bytes(palette),
                                        "layers": tuple(layers),
                                    },
                                )
                            )
                        else:
                            frames.append((pts_ms, None))
                    else:
                        frames.append((pts_ms, None))
                pcs = None
        # 其余段类型（0x20 等）忽略

    if pos < total and total - pos > 0:
        # 末尾残留不足一个包头的零碎字节：仅当不是全 0 填充时报错
        tail = view[pos:].tobytes()
        if tail.strip(b"\x00"):
            raise ValueError("SUP 末尾数据不完整")

    # 按显示集时间归并：每条画面持续到下一条显示集（下一个画面或清屏）
    cues: list[ImageCue] = []
    for index, (pts_ms, pic) in enumerate(frames):
        if pic is None:
            continue
        end_ms = 0
        for later_pts, _later_pic in frames[index + 1 :]:
            if later_pts > pts_ms:
                end_ms = later_pts
                break
        if end_ms <= pts_ms:
            end_ms = pts_ms + 3000
        cues.append(
            ImageCue(
                start_ms=pts_ms,
                end_ms=end_ms,
                x=int(pic["x"]),
                y=int(pic["y"]),
                width=int(pic["width"]),
                height=int(pic["height"]),
                video_width=int(pic["video_width"]),
                video_height=int(pic["video_height"]),
                palette=pic["palette"],
                layers=pic["layers"],
            )
        )
    return cues


def decode_image_cue(cue: ImageCue) -> bytes:
    """把一条 ``ImageCue`` 解码成 RGBA8888 字节（``width × height × 4``）。"""
    width, height = int(cue.width), int(cue.height)
    if width <= 0 or height <= 0:
        return b""
    layers = cue.layers
    if not layers:
        return bytes(width * height * 4)
    if len(layers) == 1:
        layer = layers[0]
        if (
            layer.x == cue.x
            and layer.y == cue.y
            and layer.width == width
            and layer.height == height
        ):
            try:
                rle = zlib.decompress(layer.rle)
            except zlib.error:
                return bytes(width * height * 4)
            indices = _decode_rle(rle, layer.width, layer.height)
            return _indices_to_rgba(indices, cue.palette)

    canvas = bytearray(width * height * 4)
    for layer in layers:
        try:
            rle = zlib.decompress(layer.rle)
        except zlib.error:
            continue
        indices = _decode_rle(rle, layer.width, layer.height)
        rgba = _indices_to_rgba(indices, cue.palette)
        ox = layer.x - cue.x
        oy = layer.y - cue.y
        for row in range(layer.height):
            dy = oy + row
            if dy < 0 or dy >= height:
                continue
            sx = max(0, -ox)
            ex = min(layer.width, width - ox)
            if ex <= sx:
                continue
            src_row = row * layer.width
            dst_row = dy * width + ox
            for col in range(sx, ex):
                si = (src_row + col) * 4
                alpha = rgba[si + 3]
                if alpha == 0:
                    continue
                di = (dst_row + col) * 4
                if alpha == 255:
                    canvas[di : di + 4] = rgba[si : si + 4]
                else:
                    inv = 255 - alpha
                    canvas[di] = (rgba[si] * alpha + canvas[di] * inv) // 255
                    canvas[di + 1] = (rgba[si + 1] * alpha + canvas[di + 1] * inv) // 255
                    canvas[di + 2] = (rgba[si + 2] * alpha + canvas[di + 2] * inv) // 255
                    canvas[di + 3] = min(255, alpha + (canvas[di + 3] * inv) // 255)
    return bytes(canvas)


def load_track(path: Path | str) -> SubtitleTrack:
    """解析 ASS / SSA / SRT / VTT / SUP 字幕。任何损坏都收敛到 ``error``，不抛异常。"""
    target = Path(path)
    suffix = target.suffix.lower()
    kind = suffix.lstrip(".")
    if suffix not in SUBTITLE_EXTS:
        return SubtitleTrack(
            path=target,
            kind=kind,
            error=f"不支持的字幕格式：{suffix or '无后缀'}",
        )
    if suffix == ".sup":
        try:
            image_cues = read_sup_cues(target)
        except Exception as exc:  # noqa: BLE001 - 坏字幕不能把播放器带崩
            return SubtitleTrack(
                path=target,
                kind=kind,
                error=f"字幕解析失败：{type(exc).__name__}: {exc}",
            )
        if not image_cues:
            return SubtitleTrack(path=target, kind=kind, error="SUP 字幕里没有可显示的画面。")
        return SubtitleTrack(path=target, kind=kind, image_cues=image_cues)

    cues: list[SubtitleCue] = []
    try:
        if suffix in (".ass", ".ssa"):
            parsed = AssFile.parse(target)
            for event in parsed.events:
                if event.kind != "dialogue":
                    continue
                style = str(event.values.get("Style") or "").strip()
                if _RUBY_STYLE.search(style):
                    continue
                start_ms = _ass_time_ms(event.values.get("Start", ""))
                end_ms = _ass_time_ms(event.values.get("End", ""))
                text = _clean_ass_text(event.text)
                if not text or end_ms <= start_ms:
                    continue
                x, row = _ass_position(event.text)
                cues.append(
                    SubtitleCue(
                        start_ms,
                        end_ms,
                        text,
                        style=style,
                        x=x,
                        row=row,
                    )
                )
        else:
            parsed = SubtitleFile.parse(target)
            for cue in parsed.cues:
                start_ms = int(round(cue.start * 1000))
                end_ms = int(round(cue.end * 1000))
                text = _clean_plain_text(cue.text)
                if text and end_ms > start_ms:
                    cues.append(SubtitleCue(start_ms, end_ms, text))
    except Exception as exc:  # noqa: BLE001 - 坏字幕不能把播放器带崩
        return SubtitleTrack(
            path=target,
            kind=kind,
            error=f"字幕解析失败：{type(exc).__name__}: {exc}",
        )

    if not cues:
        return SubtitleTrack(path=target, kind=kind, error="字幕里没有可显示的文本。")
    return SubtitleTrack(path=target, kind=kind, cues=cues)


def _subtitle_rank(video_stem: str, subtitle: Path) -> tuple[int, int, str]:
    stem = subtitle.stem
    video_cf = video_stem.casefold()
    sub_cf = stem.casefold()
    if sub_cf == video_cf:
        extra = ""
    else:
        extra = sub_cf[len(video_cf) :].strip(" ._-")
    tokens = {token for token in _TOKEN_SPLIT.split(extra) if token}
    if tokens & _SIMPLIFIED_TAGS:
        lang = 0
    elif not tokens:
        lang = 1
    elif tokens & _TRADITIONAL_TAGS:
        lang = 2
    else:
        lang = 3
    ext = _EXT_RANK.get(subtitle.suffix.lower(), 9)
    return (lang, ext, subtitle.name.casefold())


def find_subtitles(video_path: Path | str) -> list[Path]:
    """找出与视频同目录、同名的字幕文件（含 ``视频名.语言.ass`` 这类变体）。"""
    video = Path(video_path)
    stem = video.stem
    if not stem:
        return []
    stem_cf = stem.casefold()
    try:
        entries = list(video.parent.iterdir())
    except OSError:
        return []

    found: list[Path] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        if entry.suffix.lower() not in SUBTITLE_EXTS:
            continue
        sub_cf = entry.stem.casefold()
        if (
            sub_cf == stem_cf
            or sub_cf.startswith(stem_cf + ".")
            or sub_cf.startswith(stem_cf + " ")
        ):
            found.append(entry)
    found.sort(key=lambda path: _subtitle_rank(stem, path))
    return found


def _embedded_label(raw: embed.RawSubtitleTrack) -> str:
    label = f"内嵌 #{raw.number}"
    detail = raw.name.strip()
    if not detail:
        language = raw.language.strip()
        if language and language != "未标注":
            detail = language
    if detail:
        label += f" {detail}"
    if raw.forced:
        label += "（强制）"
    return label


def _embedded_language_rank(track: SubtitleTrack) -> int:
    text = f"{track.name} {track.language}".casefold()
    words = {word for word in re.split(r"[^0-9a-z\u4e00-\u9fff-]+", text) if word}
    if words & _SIMPLIFIED_TAGS or any(
        tag in text for tag in ("简体", "简中", "简体中文")
    ):
        return 0
    if words & _TRADITIONAL_TAGS or any(
        tag in text for tag in ("繁體", "繁体", "繁體中文")
    ):
        return 2
    return 1


def read_embedded_subtitles(
    video_path: Path | str,
    *,
    should_cancel: Callable[[], bool] | None = None,
) -> list[SubtitleTrack]:
    """读取容器内嵌字幕（MKV / WebM），转成统一的 ``SubtitleTrack``。

    文本字幕直接整理成 ``cues``；PGS 图形字幕交给 ``read_embedded_pgs_cues``
    解码成 ``image_cues``，与外挂 ``.sup`` 走同一套渲染。返回所有内嵌字幕轨
    （含无法显示的图形字幕占位，``ok`` 为 False）；可用轨道按「简体中文优先
    → 非强制 → 默认轨 → 轨号」排序。

    ``should_cancel`` 供播放页后台扫描调用，切集 / 关闭时可尽早停止读取大文件。
    """
    path = Path(video_path)
    try:
        raws = embed.read_subtitles(path, should_cancel=should_cancel)
    except Exception:  # noqa: BLE001 - 容器解析异常不能影响播放
        return []
    tracks: list[SubtitleTrack] = []
    for raw in raws:
        if should_cancel is not None and should_cancel():
            return []
        common = {
            "path": path,
            "kind": raw.kind or raw.codec.lower() or "embedded",
            "label": _embedded_label(raw),
            "embedded": True,
            "track_number": int(raw.number),
            "default": bool(raw.default),
            "forced": bool(raw.forced),
            "language": str(raw.language or ""),
            "name": str(raw.name or ""),
        }
        if raw.error:
            tracks.append(SubtitleTrack(error=raw.error, **common))
            continue
        if raw.kind == "pgs":
            try:
                image_cues = read_embedded_pgs_cues(raw.image_blocks)
            except Exception as exc:  # noqa: BLE001 - 坏 PGS 轨不能把播放器带崩
                image_cues = []
            if not image_cues:
                tracks.append(
                    SubtitleTrack(error="内嵌 PGS 字幕里没有可显示的画面。", **common)
                )
            else:
                tracks.append(SubtitleTrack(image_cues=image_cues, **common))
            continue
        cues: list[SubtitleCue] = []
        for event in raw.events:
            if raw.kind in ("ass", "ssa"):
                style = str(event.style or "").strip()
                if _RUBY_STYLE.search(style):
                    continue
                text = _clean_ass_text(event.text)
                if not text or event.end_ms <= event.start_ms:
                    continue
                x, row = _ass_position(event.text)
                cues.append(
                    SubtitleCue(
                        event.start_ms,
                        event.end_ms,
                        text,
                        style=style,
                        x=x,
                        row=row,
                    )
                )
            else:
                text = _clean_plain_text(event.text)
                if text and event.end_ms > event.start_ms:
                    cues.append(SubtitleCue(event.start_ms, event.end_ms, text))
        if not cues:
            tracks.append(SubtitleTrack(error="内嵌字幕里没有可显示的文本。", **common))
            continue
        tracks.append(SubtitleTrack(cues=cues, **common))
    usable = [track for track in tracks if track.ok]
    usable.sort(
        key=lambda track: (
            _embedded_language_rank(track),
            1 if track.forced else 0,
            0 if track.default else 1,
            track.track_number,
        )
    )
    errors = [track for track in tracks if not track.ok]
    return usable + errors


def format_ms(milliseconds: int) -> str:
    """毫秒 → ``MM:SS``（超过一小时为 ``H:MM:SS``）。"""
    total = max(0, int(milliseconds)) // 1000
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
