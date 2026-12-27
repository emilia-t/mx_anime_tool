"""内置视频播放器：参考 B 站网页端的全画面播放 + 视频内半透明悬浮控件。

播放用 QtMultimedia（PySide6 自带 FFmpeg 后端，MP4 / MKV 都能解），画面通过
``QGraphicsVideoItem`` 铺满画布；字幕由 ``core.player`` 解析成统一毫秒时间轴，
画布上方覆盖透明 ``SubtitleOverlay`` 按 ``QMediaPlayer.position()`` 绘制。

界面只有一块视频画布，所有播放控件都悬浮在视频内部：
- 顶部渐变标题层：作品名、当前集 / 文件名 / 分辨率、同名字幕状态；
- 底部半透明渐变控制层：进度条（悬停时间气泡 / 拖动预览）、播放暂停、上一集 /
  下一集、时间、选集、字幕、倍速、静音与音量、全屏；
- 选集面板 / 字幕菜单 / 倍速菜单从底部控制层上方弹出，仍在视频范围内；
- 暂停时画面中央显示大号播放键；播放中鼠标静止约 3 秒后控件与光标自动隐藏，
  移动鼠标即恢复。单击画面切换播放 / 暂停，双击画面切换全屏。
"""

from __future__ import annotations

import html
import math
import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core import bookmarks as bookmarks_mod
from ..core import config as config_mod
from ..core import framegen
from ..core import mkv as mkv_mod
from ..core import player as player_mod
from ..core import superres
from . import theme
from .bookmark_dialog import BookmarkEditDialog
from .console import ConsoleWidget
from .superres_render import SuperResolutionSurface
from .task import Task

try:  # 播放器是可选的 QtMultimedia 模块，缺了也要能打开主界面
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
    from PySide6.QtMultimediaWidgets import QGraphicsVideoItem

    _MULTIMEDIA_ERROR = ""
except Exception as exc:  # noqa: BLE001 - 缺模块或 DLL 缺失都走降级页
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    QVideoSink = None  # type: ignore[assignment]
    QGraphicsVideoItem = None  # type: ignore[assignment]
    _MULTIMEDIA_ERROR = f"{type(exc).__name__}: {exc}"

SPEEDS: tuple[tuple[str, float], ...] = (
    ("0.5x", 0.5),
    ("0.75x", 0.75),
    ("1.0x", 1.0),
    ("1.25x", 1.25),
    ("1.5x", 1.5),
    ("2.0x", 2.0),
)
POLL_MS = 50
SUB_ANIM_MS = 33  # 字幕动画刷新间隔（约 30fps，平滑滚动/位移又不过度占用主线程）
HUD_HIDE_MS = 3000  # 播放中静止这么久后收起悬浮控件与光标
CLICK_DELAY_MS = 220  # 单击 / 双击区分窗口（单击切播放，双击切全屏）

# HUD 固定在视频画面上，恒用深色半透明底 + 浅色字（与 B 站一致，不随应用主题变浅）
HUD_TEXT = "#F3F8FC"
HUD_TEXT_DIM = "rgba(243, 248, 252, 0.72)"
HUD_ACCENT = "#46D3B6"
HUD_ACCENT_SOFT = "#7CEBD2"
HUD_ACCENT_INK = "#04231E"
HUD_STATUS_COLORS = {
    "muted": "#B4C5D5",
    "ok": "#7CEBD2",
    "warn": "#F2B65A",
    "error": "#FF8585",
}
TOP_HUD_H = 72
TOP_HUD_H_FULL = 78
BOTTOM_HUD_H = 90
BOTTOM_HUD_H_FULL = 100
HUD_RADIUS = 0.0  # 画面与悬浮层都用直角，避免四角露出页面底色
EPISODE_PANEL_W = 372
EPISODE_PANEL_CHROME_H = 88  # 面板上下边距 + 标题行 + 间距 + 底部跳转行
EPISODE_ITEM_H = 32
EPISODE_ITEM_GAP = 6

# ---- 加载界面（灰色画面 + 中央点状环形动效）----
LOADING_BG = "#3A3A3A"  # 中性灰底，不跟随应用主题
LOADING_DOT_COLOR = "#F2F2F2"
LOADING_DOT_COUNT = 12
LOADING_RING_RADIUS = 22.0
LOADING_DOT_RADIUS = 3.4
LOADING_FRAME_MS = 16
LOADING_SPIN_PERIOD_MS = 1050.0  # 点状高亮绕环一圈的时长
LOADING_GUARD_MS = 30_000  # 兜底：后端迟迟不给信号时也不要永久停在加载页


class SubtitleOverlay(QWidget):
    """覆盖在视频上的透明字幕层。

    普通字幕保持白字黑描边、底部居中；ASS 里带坐标 / 动画 / Banner 效果的
    事件由 ``SubtitleFrame.layers`` 驱动，按脚本坐标映射到视频显示区域绘制。
    字形路径按（字体、字号、文本）缓存，滚动与逐帧动画只做平移 / 缩放 / 透明度，
    不会每帧重新排版描边整段文字。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._text = ""
        self._frame = None  # type: ignore[assignment]
        self._image: QImage | None = None
        self._image_box = (0, 0, 0, 0)
        self._image_video = (0, 0)
        self._video_rect = QRectF()
        self._placeholder = True
        self._placeholder_title = "在「动漫仓库」点击「立即播放」开始观看"
        self._placeholder_sub = "播放页会留在顶部标签栏，可多开 / 随时切换；切到其他工具也会继续播放"
        self._bottom_reserve = 0.0
        # 样式层文字 → 预渲染的透明贴图（QPainterPath 只在首次出现时栅格化一次）
        self._sprite_cache: dict[tuple, tuple] = {}
        # 普通底部字幕整块 → 预渲染贴图（避免滚动字幕每帧重描一遍底部文字）
        self._plain_cache: dict[tuple, tuple] = {}

    def set_text(self, text: str) -> None:
        text = text or ""
        had_frame = self._frame is not None
        if text != self._text or (not text and self._image is not None) or had_frame:
            self._frame = None
            self._text = text
            if not text:
                self._image = None
            self.update()

    def set_frame(self, frame) -> None:
        """显示某一时刻的完整字幕画面（纯文本 + ASS 样式层）。"""
        if frame is None:
            frame = player_mod.SubtitleFrame()
        if frame == self._frame:
            return
        self._frame = frame
        self._text = frame.plain_text or ""
        if self._text or frame.layers:
            self._image = None
        self.update()

    def set_image(
        self,
        image: QImage | None,
        *,
        x: int = 0,
        y: int = 0,
        width: int = 0,
        height: int = 0,
        video_width: int = 0,
        video_height: int = 0,
    ) -> None:
        """显示 / 清除 PGS 图形字幕画面（坐标为视频原始分辨率下的像素）。"""
        if image is None:
            if self._image is not None:
                self._image = None
                self.update()
            return
        self._frame = None
        box = (int(x), int(y), int(width), int(height))
        video = (int(video_width), int(video_height))
        if image is self._image and box == self._image_box and video == self._image_video:
            return
        self._image = image
        self._image_box = box
        self._image_video = video
        self._text = ""
        self.update()

    def set_video_rect(self, rect: QRectF) -> None:
        if rect != self._video_rect:
            self._video_rect = QRectF(rect)
            self.update()

    def set_bottom_reserve(self, px: float) -> None:
        """底部控制层显示时为字幕让出高度（B 站：控件出现时字幕上移）。"""
        px = max(0.0, float(px))
        if abs(px - self._bottom_reserve) > 0.5:
            self._bottom_reserve = px
            self.update()

    def set_placeholder(self, visible: bool, title: str = "", sub: str = "") -> None:
        self._placeholder = bool(visible)
        if title:
            self._placeholder_title = title
        if sub:
            self._placeholder_sub = sub
        self.update()

    @staticmethod
    def _wrap(line: str, fm: QFontMetrics, max_width: float) -> list[str]:
        if fm.horizontalAdvance(line) <= max_width:
            return [line]
        out: list[str] = []
        current = ""
        for char in line:
            candidate = current + char
            if current and fm.horizontalAdvance(candidate) > max_width:
                # 英文尽量在空格处折行，中文直接逐字折
                cut = current.rfind(" ")
                if 0 < cut < len(current) - 1:
                    out.append(current[:cut].rstrip())
                    current = current[cut + 1 :] + char
                else:
                    out.append(current.rstrip())
                    current = char.lstrip()
            else:
                current = candidate
        if current.strip():
            out.append(current.strip())
        return out or [line]

    def _display_rect(self) -> QRectF:
        rect = self._video_rect
        if rect.width() <= 20 or rect.height() <= 20:
            rect = QRectF(self.rect())
        return rect

    def _bottom_y(self, rect: QRectF) -> float:
        return (
            rect.bottom()
            - max(10.0, rect.height() * 0.045)
            - min(self._bottom_reserve, rect.height() * 0.25)
        )

    # ------------------------------------------------------------------ ASS 样式层

    @staticmethod
    def _layer_font(layer, px_size: int, spacing: float) -> QFont:
        style = layer.style
        font = QFont()
        families = list(theme.SANS_FAMILIES)
        if style.font:
            families = [style.font] + [name for name in families if name != style.font]
        font.setFamilies(families)
        font.setPixelSize(max(1, int(px_size)))
        font.setWeight(QFont.Weight.Bold if style.bold else QFont.Weight.Normal)
        font.setItalic(bool(style.italic))
        if abs(spacing) > 1e-6:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return font

    @staticmethod
    def _split_run_lines(runs):
        """把带颜色 / 换行的 run 序列拆成按行分组的 run 列表。"""
        lines: list[tuple] = []
        current: list = []
        for run in runs or ():
            parts = (run.text or "").split("\n")
            for index, part in enumerate(parts):
                if index:
                    lines.append(tuple(current))
                    current = []
                if part:
                    if run.text == "\n":
                        continue
                    current.append(
                        player_mod.SubtitleRun(part, run.color, run.outline_color)
                    )
        lines.append(tuple(current))
        return lines

    def _layer_lines(self, layer):
        runs = layer.runs
        if runs:
            return self._split_run_lines(runs)
        return self._split_run_lines((player_mod.SubtitleRun(layer.text or ""),))

    def _text_sprite(
        self,
        line,
        layer,
        px_size: int,
        spacing: float,
        outline_px: float,
    ):
        """返回 (透明 QPixmap, 相对基线的包围盒, 宽度, ascent, descent)。

        ``line`` 可以是纯字符串，也可以是同一行里带不同颜色的 ``SubtitleRun``
        序列。中文描边路径（CJK 字形 + 圆角描边）在 Windows 上单次
        ``strokePath`` 就要几十毫秒；滚动 / 逐字动画每帧只平移、缩放和改
        透明度，所以把描边和填充一次性画进带 DPR 的透明位图，后续帧直接
        blit 位图；不同颜色分段共用同一张行贴图，仍只做一次位图拷贝。
        """
        style = layer.style
        if isinstance(line, str):
            raw_runs = (player_mod.SubtitleRun(line),)
        else:
            raw_runs = tuple(line or ())
        segments: list[tuple[str, str, str]] = []
        for run in raw_runs:
            piece = run.text or ""
            if not piece:
                continue
            fill = run.color or style.primary_color or "#FFFFFF"
            outline_color = run.outline_color or style.outline_color or "#000000"
            segments.append((piece, fill, outline_color))
        if not segments:
            segments = [("", style.primary_color or "#FFFFFF", style.outline_color or "#000000")]
        full_text = "".join(piece for piece, _fill, _outline in segments)
        outline = max(0.0, float(style.outline))
        dpr = max(1.0, float(self.devicePixelRatioF()))
        key = (
            style.font,
            bool(style.bold),
            bool(style.italic),
            int(px_size),
            round(float(spacing), 2),
            round(float(outline_px), 2),
            tuple(segments),
            round(dpr, 3),
        )
        cached = self._sprite_cache.get(key)
        if cached is not None:
            return cached
        font = self._layer_font(layer, px_size, spacing)
        fm = QFontMetricsF(font)
        width = fm.horizontalAdvance(full_text) if full_text else 0.0
        ascent = fm.ascent()
        descent = fm.descent()
        paths: list[tuple[QPainterPath, str, str]] = []
        bounds = QRectF()
        prefix = ""
        for piece, fill, outline_color in segments:
            path = QPainterPath()
            if piece:
                offset_x = fm.horizontalAdvance(prefix) if prefix else 0.0
                path.addText(QPointF(offset_x, 0.0), font, piece)
                prefix += piece
            if path.isEmpty():
                continue
            piece_bounds = path.boundingRect()
            bounds = piece_bounds if bounds.isEmpty() else bounds.united(piece_bounds)
            paths.append((path, fill, outline_color))
        if bounds.isEmpty():
            bounds = QRectF(0.0, -ascent, max(0.0, width), max(1.0, ascent + descent))
        pad = (outline_px * 0.5 if outline > 0 else 0.0) + 2.0
        bounds = bounds.adjusted(-pad, -pad, pad, pad)
        pix = QPixmap(
            max(1, math.ceil(bounds.width() * dpr)),
            max(1, math.ceil(bounds.height() * dpr)),
        )
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(dpr)
        if paths:
            painter = QPainter(pix)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                painter.translate(-bounds.left(), -bounds.top())
                if outline > 0:
                    for path, _fill, outline_color in paths:
                        pen = QPen(
                            QColor(outline_color),
                            max(1.6, outline_px),
                            Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin,
                        )
                        painter.strokePath(path, pen)
                for path, fill, _outline_color in paths:
                    painter.fillPath(path, QColor(fill))
            finally:
                painter.end()
        entry = (pix, bounds, width, ascent, descent)
        if len(self._sprite_cache) >= 512:
            self._sprite_cache.clear()
        self._sprite_cache[key] = entry
        return entry

    @staticmethod
    def _group_layers(layers):
        groups: dict[tuple, list] = {}
        for layer in layers:
            if layer.kind == "banner":
                key = (
                    "banner",
                    layer.text,
                    layer.style,
                    layer.runs,
                    layer.elapsed_ms,
                    layer.banner_delay,
                    bool(layer.banner_ltr),
                    layer.banner_fade,
                )
            else:
                key = (
                    "text",
                    layer.text,
                    layer.style,
                    layer.runs,
                    bool(layer.fixed),
                    round(float(layer.x), 2),
                    round(float(layer.y), 2),
                    int(layer.align),
                    round(float(layer.scale_x), 3),
                    round(float(layer.scale_y), 3),
                )
            entry = groups.get(key)
            if entry is None:
                groups[key] = [layer, max(0.0, min(1.0, float(layer.opacity)))]
            else:
                prev = entry[1]
                cur = max(0.0, min(1.0, float(layer.opacity)))
                # 同一位置叠了多层半透明事件（如 4 层描边 / 渐显）：合并透明度，少画几次
                entry[1] = 1.0 - (1.0 - prev) * (1.0 - cur)
        return list(groups.values())

    @staticmethod
    def _boxes_overlap(a, b) -> bool:
        return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]

    def _collision_shift(
        self,
        box,
        placed: list[tuple[float, float, float, float]],
        v_mode: int,
        gap: float,
    ) -> float:
        """与已排版图层重叠时上下挪开：顶部对齐往下推、底部对齐往上推。"""
        if box is None:
            return 0.0
        left, top, right, bottom = box
        dy = 0.0
        for _ in range(len(placed) + 2):
            moved = (left, top + dy, right, bottom + dy)
            hits = [other for other in placed if self._boxes_overlap(moved, other)]
            if not hits:
                return dy
            if v_mode == 0:  # 底部对齐：整体上移，放到碰撞图层上方
                target = min(other[1] for other in hits) - gap
                dy += target - (bottom + dy)
            else:  # 顶部 / 居中：整体下移，放到碰撞图层下方
                target = max(other[3] for other in hits) + gap
                dy += target - (top + dy)
        return dy

    def _text_layer_geometry(self, layer, rect: QRectF, sx: float, sy: float):
        style = layer.style
        px_size = max(1, int(round(style.size * sy)))
        spacing = float(style.spacing) * sx
        ax = rect.left() + float(layer.x) * sx
        ay = rect.top() + float(layer.y) * sy
        lines = self._layer_lines(layer)
        align = int(layer.align) if 1 <= int(layer.align) <= 9 else 2
        h_mode = (align - 1) % 3  # 0 左 / 1 中 / 2 右
        v_mode = (align - 1) // 3  # 0 下 / 1 中 / 2 上
        outline_px = self._outline_px(style, sy)
        sprites = [
            self._text_sprite(line_runs, layer, px_size, spacing, outline_px)
            for line_runs in lines
        ]
        line_gap = max(1.0, px_size * 0.12)
        heights = [max(1.0, sprite[3] + sprite[4]) for sprite in sprites]
        total_h = sum(heights) + line_gap * max(0, len(heights) - 1)
        if v_mode == 2:  # 顶部对齐：y 是文字块上沿
            block_top = 0.0
        elif v_mode == 1:  # 垂直居中
            block_top = -total_h / 2.0
        else:  # 底部对齐：y 是文字块下沿
            block_top = -total_h
        scale_x = float(layer.scale_x)
        scale_y = float(layer.scale_y)
        cursor_y = block_top
        placements: list[tuple[QPointF, QPixmap]] = []
        left = top = right = bottom = None
        for (pix, bounds, width, ascent, _descent), line_h in zip(sprites, heights):
            if h_mode == 2:
                off_x = -width
            elif h_mode == 1:
                off_x = -width / 2.0
            else:
                off_x = 0.0
            baseline = cursor_y + ascent
            draw_x = off_x + float(bounds.left())
            draw_y = baseline + float(bounds.top())
            placements.append((QPointF(draw_x, draw_y), pix))
            x1 = ax + draw_x * scale_x
            x2 = ax + (draw_x + bounds.width()) * scale_x
            y1 = ay + draw_y * scale_y
            y2 = ay + (draw_y + bounds.height()) * scale_y
            left = x1 if left is None else min(left, x1)
            right = x2 if right is None else max(right, x2)
            top = y1 if top is None else min(top, y1)
            bottom = y2 if bottom is None else max(bottom, y2)
            cursor_y += line_h + line_gap
        box = (left, top, right, bottom) if left is not None else None
        return ax, ay, scale_x, scale_y, placements, box, v_mode, line_gap

    def _paint_frame_layers(self, painter: QPainter, rect: QRectF) -> None:
        frame = self._frame
        if frame is None or not frame.layers:
            return
        res_x = max(1.0, float(frame.play_res_x))
        res_y = max(1.0, float(frame.play_res_y))
        sx = rect.width() / res_x
        sy = rect.height() / res_y
        painter.save()
        painter.setClipRect(rect)
        placed: list[tuple[float, float, float, float]] = []
        for layer, opacity in self._group_layers(frame.layers):
            if opacity <= 0.004:
                continue
            if layer.kind == "banner":
                self._paint_banner_layer(painter, rect, layer, opacity, sx, sy)
                continue
            geometry = self._text_layer_geometry(layer, rect, sx, sy)
            box = geometry[5]
            y_shift = 0.0
            if not layer.fixed and box is not None:
                y_shift = self._collision_shift(box, placed, geometry[6], geometry[7])
                placed.append((box[0], box[1] + y_shift, box[2], box[3] + y_shift))
            self._paint_text_layer(painter, layer, opacity, geometry, y_shift)
        painter.restore()

    @staticmethod
    def _outline_px(style, sy: float) -> float:
        outline = max(0.0, float(style.outline))
        if outline <= 0.0:
            return 0.0
        return max(1.6, outline * 2.0 * sy)

    def _paint_text_layer(
        self,
        painter: QPainter,
        layer,
        opacity: float,
        geometry,
        y_shift: float = 0.0,
    ) -> None:
        ax, ay, scale_x, scale_y, placements, _box, _v_mode, _line_gap = geometry
        painter.save()
        painter.setOpacity(opacity)
        if abs(scale_x - 1.0) > 1e-4 or abs(scale_y - 1.0) > 1e-4:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.translate(ax, ay + y_shift)
        painter.scale(scale_x, scale_y)
        for pos, pix in placements:
            painter.drawPixmap(pos, pix)
        painter.restore()

    def _paint_banner_layer(
        self,
        painter: QPainter,
        rect: QRectF,
        layer,
        opacity: float,
        sx: float,
        sy: float,
    ) -> None:
        if not layer.text:
            return
        style = layer.style
        px_size = max(1, int(round(style.size * sy)))
        spacing = float(style.spacing) * sx
        outline_px = self._outline_px(style, sy)
        if layer.runs:
            banner_runs = []
            for run in layer.runs:
                piece = (run.text or "").replace("\n", " ")
                if piece:
                    banner_runs.append(
                        player_mod.SubtitleRun(piece, run.color, run.outline_color)
                    )
            line_runs = tuple(banner_runs)
        else:
            line_runs = (player_mod.SubtitleRun(layer.text or ""),)
        pix, bounds, width, ascent, _descent = self._text_sprite(
            line_runs, layer, px_size, spacing, outline_px
        )
        delay = max(0.001, float(layer.banner_delay))
        moved = float(layer.elapsed_ms) / delay * sx  # 每 delay 毫秒移动 1 个脚本像素
        if layer.banner_ltr:
            left = rect.left() - width + moved
        else:
            left = rect.right() - moved
        top = rect.top() + float(style.margin_v) * sy
        baseline = top + ascent
        painter.save()
        painter.setOpacity(opacity)
        painter.drawPixmap(QPointF(left + bounds.left(), baseline + bounds.top()), pix)
        painter.restore()

    # ------------------------------------------------------------------ 绘制

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        viewport = QRectF(self.rect())
        if self._placeholder:
            self._paint_placeholder(painter, viewport)
            painter.end()
            return
        frame = self._frame
        text = frame.plain_text if frame is not None else self._text
        if not text and self._image is None and not (frame is not None and frame.layers):
            painter.end()
            return

        rect = self._display_rect()
        if self._image is not None:
            video_w, video_h = self._image_video
            if video_w <= 0 or video_h <= 0:
                video_w, video_h = self._image.width(), self._image.height()
            if video_w > 0 and video_h > 0:
                sx = rect.width() / float(video_w)
                sy = rect.height() / float(video_h)
                ix, iy, iw, ih = self._image_box
                target = QRectF(
                    rect.left() + ix * sx,
                    rect.top() + iy * sy,
                    iw * sx,
                    ih * sy,
                )
                # 控制层出现时把贴近底部的图形字幕上移，避免被遮挡
                free_bottom = self._bottom_y(rect)
                if target.bottom() > free_bottom:
                    target.translate(0.0, free_bottom - target.bottom())
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawImage(target, self._image)
        if frame is not None and frame.layers:
            self._paint_frame_layers(painter, rect)
        if text:
            plain_runs = frame.plain_runs if frame is not None else ()
            self._paint_plain_text(painter, rect, text, plain_runs)
        painter.end()

    def _paint_plain_text(
        self,
        painter: QPainter,
        rect: QRectF,
        text: str,
        runs=(),
    ) -> None:
        if not text:
            return
        dpr = max(1.0, float(self.devicePixelRatioF()))
        runs_key = tuple(
            (run.text, run.color, run.outline_color) for run in runs
        )
        key = (
            text,
            runs_key,
            round(rect.left(), 2),
            round(rect.top(), 2),
            round(rect.width(), 2),
            round(rect.height(), 2),
            round(self._bottom_reserve, 2),
            round(dpr, 3),
        )
        cached = self._plain_cache.get(key)
        if cached is None:
            cached = self._build_plain_sprite(rect, text, dpr, runs)
            if cached is None:
                return
            if len(self._plain_cache) >= 8:
                self._plain_cache.clear()
            self._plain_cache[key] = cached
        pix, origin = cached
        painter.drawPixmap(origin, pix)

    def _build_plain_sprite(self, rect: QRectF, text: str, dpr: float, runs=()):
        """把普通底部字幕（含换行、居中、黑描边与分段颜色）渲染成一张透明贴图。"""
        bottom = self._bottom_y(rect)
        max_width = max(60.0, rect.width() * 0.90)
        font_px = int(round(max(16, min(56, rect.height() * 0.052))))
        font = theme.ui_font(font_px, 600)
        fm = QFontMetrics(font)
        if runs:
            source_lines = self._split_run_lines(runs)
        else:
            source_lines = tuple(
                (player_mod.SubtitleRun(part),) for part in text.split("\n")
            )

        def to_segments(chars):
            segs: list[tuple[str, str, str]] = []
            for ch, fill, outline_color in chars:
                if segs and segs[-1][1] == fill and segs[-1][2] == outline_color:
                    segs[-1] = (segs[-1][0] + ch, fill, outline_color)
                else:
                    segs.append((ch, fill, outline_color))
            return segs

        def wrap_chars(chars):
            if fm.horizontalAdvance("".join(ch for ch, _f, _o in chars)) <= max_width:
                return [chars]
            lines: list[list[tuple[str, str, str]]] = []
            current: list[tuple[str, str, str]] = []
            for item in chars:
                ch = item[0]
                if current:
                    current_text = "".join(c for c, _f, _o in current)
                    if fm.horizontalAdvance(current_text + ch) > max_width:
                        cut = current_text.rfind(" ")
                        if 0 < cut < len(current_text) - 1:
                            lines.append(current[:cut])
                            current = list(current[cut + 1 :])
                            while current and current[0][0].isspace():
                                current.pop(0)
                            if not ch.isspace():
                                current.append(item)
                        else:
                            lines.append(current)
                            current = [] if ch.isspace() else [item]
                        continue
                current.append(item)
            if current:
                lines.append(current)
            cleaned: list[list[tuple[str, str, str]]] = []
            for line in lines:
                while line and line[-1][0].isspace():
                    line.pop()
                if line:
                    cleaned.append(line)
            return cleaned

        wrapped_lines: list[list[tuple[str, str, str]]] = []
        for line_runs in source_lines:
            chars: list[tuple[str, str, str]] = []
            for run in line_runs:
                fill = run.color or "#F7FAFC"
                outline_color = run.outline_color or ""
                for ch in run.text or "":
                    chars.append((ch, fill, outline_color))
            while chars and chars[0][0].isspace():
                chars.pop(0)
            while chars and chars[-1][0].isspace():
                chars.pop()
            if not chars:
                continue
            for wrapped in wrap_chars(chars):
                segments = to_segments(wrapped)
                if segments:
                    wrapped_lines.append(segments)
        if not wrapped_lines:
            return None

        line_gap = max(2.0, font_px * 0.16)
        line_height = fm.height()
        total_height = len(wrapped_lines) * line_height + (len(wrapped_lines) - 1) * line_gap
        top = max(rect.top() + 4, bottom - total_height)

        paths: list[tuple[QPainterPath, str, str]] = []
        bounds = QRectF()
        y = top
        for segments in wrapped_lines:
            line_text = "".join(part for part, _fill, _outline in segments)
            width = fm.horizontalAdvance(line_text)
            x = rect.center().x() - width / 2.0
            baseline = y + fm.ascent()
            prefix = ""
            for part, fill, outline_color in segments:
                offset = fm.horizontalAdvance(prefix) if prefix else 0.0
                path = QPainterPath()
                path.addText(QPointF(x + offset, baseline), font, part)
                piece_bounds = path.boundingRect()
                bounds = piece_bounds if bounds.isEmpty() else bounds.united(piece_bounds)
                paths.append((path, fill, outline_color))
                prefix += part
            y += line_height + line_gap
        if bounds.isEmpty():
            return None

        outline_px = max(3.0, font_px * 0.13)
        pad = outline_px * 0.5 + 2.0
        bounds = bounds.adjusted(-pad, -pad, pad, pad)
        pix = QPixmap(
            max(1, math.ceil(bounds.width() * dpr)),
            max(1, math.ceil(bounds.height() * dpr)),
        )
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(dpr)
        painter = QPainter(pix)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.translate(-bounds.left(), -bounds.top())
            for path, _fill, outline_color in paths:
                pen_color = QColor(outline_color) if outline_color else QColor(0, 0, 0)
                if not pen_color.isValid():
                    pen_color = QColor(0, 0, 0)
                pen_color.setAlpha(235)
                outline = QPen(
                    pen_color,
                    outline_px,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.strokePath(path, outline)
            for path, fill, _outline_color in paths:
                fill_color = QColor(fill) if fill else QColor("#F7FAFC")
                if not fill_color.isValid():
                    fill_color = QColor("#F7FAFC")
                painter.fillPath(path, fill_color)
        finally:
            painter.end()
        return pix, bounds.topLeft()

    def _paint_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        # 视频画布固定黑底，占位文案不跟随主题翻成深色，否则白昼模式下看不清
        center = rect.center()
        badge_r = 27.0
        badge = QRectF(
            center.x() - badge_r, center.y() - badge_r - 52, badge_r * 2, badge_r * 2
        )
        painter.setPen(QPen(QColor(255, 255, 255, 56), 1.4))
        painter.setBrush(QColor("#111C26"))
        painter.drawEllipse(badge)
        triangle = QPainterPath()
        tx = center.x() + 2.0
        ty = badge.center().y()
        triangle.moveTo(tx - 7.0, ty - 10.0)
        triangle.lineTo(tx + 10.0, ty)
        triangle.lineTo(tx - 7.0, ty + 10.0)
        triangle.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(HUD_ACCENT))
        painter.drawPath(triangle)

        title_font = theme.ui_font(16, 600)
        sub_font = theme.ui_font(12, 400)
        painter.setFont(title_font)
        painter.setPen(QColor("#F1F6FB"))
        title_rect = QRectF(
            rect.left() + 12, badge.bottom() + 16, rect.width() - 24, 28
        )
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            self._placeholder_title,
        )
        painter.setFont(sub_font)
        painter.setPen(QColor("#93A7BA"))
        sub_rect = QRectF(rect.left() + 16, title_rect.bottom() + 2, rect.width() - 32, 40)
        painter.drawText(
            sub_rect,
            Qt.AlignmentFlag.AlignHCenter
            | Qt.AlignmentFlag.AlignTop
            | Qt.TextFlag.TextWordWrap,
            self._placeholder_sub,
        )


class LoadingOverlay(QWidget):
    """播放器加载界面：不透明灰色画面，中央一圈明暗渐变的点在旋转。

    覆盖在视频 / 超分输出与字幕层之上、悬浮控件之下；吃不到鼠标事件。
    只在加载时显示并转动，停止后隐藏且定时器停掉，不空转占用 CPU。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerLoadingOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._active = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(LOADING_FRAME_MS)
        self._timer.timeout.connect(self._on_tick)
        self.hide()

    # ---- 状态 / 动画 ----
    def is_loading(self) -> bool:
        return bool(self._active)

    @property
    def phase(self) -> float:
        return float(self._phase)

    @staticmethod
    def dot_opacity(index: int, count: int, phase: float) -> float:
        """第 index 个点的透明度：亮度头在当前 phase 处，逆时针拖出渐暗尾巴。"""
        count = max(1, int(count))
        delta = (float(phase) - float(index) / count) % 1.0
        return 0.10 + 0.90 * ((1.0 - delta) ** 2.2)

    def start(self) -> None:
        if not self._active:
            self._phase = 0.0
        self._active = True
        self.show()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def stop(self) -> None:
        self._active = False
        self._timer.stop()
        self.hide()

    def advance(self, step_ms: float = LOADING_FRAME_MS) -> None:
        """推进动画相位（正常由定时器驱动，测试可直接调用）。"""
        step = max(0.0, float(step_ms))
        self._phase = (self._phase + step / LOADING_SPIN_PERIOD_MS) % 1.0
        self.update()

    def _on_tick(self) -> None:
        if self._active:
            self.advance(LOADING_FRAME_MS)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self._active and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._timer.stop()
        super().hideEvent(event)

    # ---- 绘制 ----
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            rect = QRectF(self.rect())
            painter.fillRect(self.rect(), QColor(LOADING_BG))
            if rect.width() <= 0 or rect.height() <= 0:
                return
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            center = rect.center()
            scale = max(0.72, min(1.35, min(rect.width(), rect.height()) / 240.0))
            ring_r = LOADING_RING_RADIUS * scale
            dot_r = LOADING_DOT_RADIUS * scale
            painter.setPen(Qt.PenStyle.NoPen)
            base = QColor(LOADING_DOT_COLOR)
            for index in range(LOADING_DOT_COUNT):
                angle = -math.pi / 2.0 + index * 2.0 * math.pi / LOADING_DOT_COUNT
                color = QColor(base)
                color.setAlphaF(self.dot_opacity(index, LOADING_DOT_COUNT, self._phase))
                painter.setBrush(color)
                painter.drawEllipse(
                    QPointF(
                        center.x() + math.cos(angle) * ring_r,
                        center.y() + math.sin(angle) * ring_r,
                    ),
                    dot_r,
                    dot_r,
                )
        finally:
            painter.end()


class VideoCanvas(QGraphicsView):
    """视频画布：黑底 + 视频画面（QGraphicsVideoItem 或超分输出层）+ 字幕覆盖层。"""

    native_size_changed = Signal(int, int)
    double_clicked = Signal()
    clicked = Signal()
    sr_notice = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("videoCanvas")
        # 画布不抢键盘焦点：QGraphicsView 默认 StrongFocus，点击画面或页面首次显示时
        # 会把焦点吸到画布上，并用方向键滚动场景，导致播放页的 ←/→/↑/↓ 快捷键失效。
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.video_item = None
        if QGraphicsVideoItem is not None:
            self.video_item = QGraphicsVideoItem()
            self.video_item.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            self.video_item.setSize(QSizeF(1280, 720))
            self.video_item.setPos(0, 0)
            self.scene.addItem(self.video_item)
            self.video_item.nativeSizeChanged.connect(self._on_native_size)
        self.scene.setSceneRect(0, 0, 1280, 720)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QColor("#000000"))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(300, 180)
        self.viewport().setMouseTracking(True)

        self.overlay = SubtitleOverlay(self.viewport())
        self.overlay.setGeometry(self.viewport().rect())
        # 超分辨率输出层（放在字幕层与 HUD 下方，仅在启用超分时显示）
        self.sr_surface: SuperResolutionSurface | None = None
        try:
            self.sr_surface = SuperResolutionSurface(self.viewport())
            self.sr_surface.backend_changed.connect(self.sr_notice.emit)
            self.sr_surface.hide()
            self.sr_surface.lower()
        except Exception:  # noqa: BLE001 - 环境不支持 OpenGL 时不影响普通播放
            self.sr_surface = None
        # 加载界面：盖住视频 / 超分输出与字幕层，悬浮控件由上层在 _raise_hud 中抬到它上面
        self.loading_overlay = LoadingOverlay(self.viewport())
        self.loading_overlay.setGeometry(self.viewport().rect())
        self.loading_overlay.hide()
        self._sr_active = False
        self._has_video = False
        self._last_native_size = (0, 0)
        self._fill_canvas = True
        self._fit()

        # 单击延迟触发（等双击窗口过去），双击则取消单击，避免双击全屏顺手暂停
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(CLICK_DELAY_MS)
        self._click_timer.timeout.connect(self._emit_click)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 即使被外部代码 / 平台重新授予焦点，也把按键交还给播放页，不让 QGraphicsView 吃掉方向键
        event.ignore()

    # ---- 视频项尺寸 / 布局 ----
    def _on_native_size(self, size: QSizeF) -> None:
        if size.width() <= 0 or size.height() <= 0:
            return
        self.set_native_size(int(size.width()), int(size.height()), force=True)

    def set_native_size(self, width: int, height: int, *, force: bool = False) -> None:
        """设置视频原生尺寸：同步场景 / 视频项 / 适配画布，必要时通知上层。"""
        if width <= 0 or height <= 0:
            return
        size = QSizeF(width, height)
        if self.video_item is not None:
            self.video_item.setSize(size)
            self.video_item.setPos(0, 0)
        self.scene.setSceneRect(0.0, 0.0, float(width), float(height))
        self._fit()
        if force or (width, height) != self._last_native_size:
            self._last_native_size = (width, height)
            self.native_size_changed.emit(width, height)

    def set_sr_mode(self, mode: str) -> None:
        if self.sr_surface is not None:
            self.sr_surface.set_mode(mode)
            self.sr_surface.update()

    def set_sr_active(self, active: bool) -> None:
        """切换普通视频项 / 超分辨率输出层；保持字幕与 HUD 覆盖在最上方。"""
        active = bool(active) and self.sr_surface is not None
        self._sr_active = active
        if self.sr_surface is None:
            return
        if active:
            if self.video_item is not None:
                self.video_item.setVisible(False)
            self._fit()
            self.sr_surface.setGeometry(self._overlay_video_rect())
            self.sr_surface.show()
            self.sr_surface.activate_backend()
            self.sr_surface.lower()
        else:
            self.sr_surface.hide()
            self.sr_surface.clear()
            if self.video_item is not None:
                self.video_item.setVisible(self._has_video)
            self._fit()
            self.sr_surface.lower()
        self._sync_overlay()

    def is_sr_active(self) -> bool:
        return bool(self._sr_active)

    def set_fill_canvas(self, fill: bool) -> None:
        """窗口模式铺满画布（裁掉取整误差的 <1px），全屏时完整显示不裁切。"""
        fill = bool(fill)
        if fill != self._fill_canvas:
            self._fill_canvas = fill
            self._fit()

    def _fit(self) -> None:
        """不用 fitInView（它会固定留 2px 边距形成一圈黑边），自己算缩放并居中。

        画布贴着视频宽高比时 scale 用较大值：画面刚好铺满视口，四边没有黑边；
        全屏且屏幕比例与视频不同时才用较小值，完整保留画面（上下或左右自然留白）。
        """
        viewport = self.viewport()
        vw, vh = viewport.width(), viewport.height()
        rect = self.scene.sceneRect()
        if vw <= 0 or vh <= 0 or rect.width() <= 0 or rect.height() <= 0:
            self._sync_overlay()
            return
        sx = vw / rect.width()
        sy = vh / rect.height()
        scale = max(sx, sy) if self._fill_canvas else min(sx, sy)
        self.setTransform(QTransform.fromScale(scale, scale))
        self.centerOn(rect.center())
        self._sync_overlay()

    def _overlay_video_rect(self):
        viewport = self.viewport().rect()
        if self.video_item is not None and self._has_video:
            mapped = self.mapFromScene(
                self.video_item.sceneBoundingRect()
            ).boundingRect()
            clipped = mapped.intersected(viewport)
            if not clipped.isEmpty():
                return clipped
        return viewport

    def _sync_overlay(self) -> None:
        viewport = self.viewport().rect()
        self.overlay.setGeometry(viewport)
        self.loading_overlay.setGeometry(viewport)
        if self.sr_surface is not None:
            self.sr_surface.setGeometry(self._overlay_video_rect())
            if self._sr_active:
                self.sr_surface.lower()
        if self.video_item is not None and self._has_video:
            mapped = self.mapFromScene(self.video_item.sceneBoundingRect()).boundingRect()
            self.overlay.set_video_rect(QRectF(mapped.intersected(viewport)))
        else:
            self.overlay.set_video_rect(QRectF(viewport))

    def show_loading(self) -> None:
        """显示加载界面（灰色底 + 中央点状环形动效）。"""
        self.loading_overlay.start()
        self.loading_overlay.raise_()
        self.overlay.raise_()

    def hide_loading(self) -> None:
        self.loading_overlay.stop()

    def is_loading(self) -> bool:
        return self.loading_overlay.is_loading()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._fit()

    def prepare_video(self) -> None:
        """开始加载视频：收起占位提示，露出视频画面（或超分辨率输出层）。"""
        self._has_video = True
        self._last_native_size = (0, 0)
        if self.video_item is not None:
            self.video_item.setVisible(not self._sr_active)
        self.overlay.set_placeholder(False)
        self.overlay.set_text("")
        self.scene.setSceneRect(0, 0, 1280, 720)
        if self.video_item is not None:
            self.video_item.setSize(QSizeF(1280, 720))
        if self.sr_surface is not None and self._sr_active:
            self.sr_surface.clear()
            self.sr_surface.show()
            self.sr_surface.lower()
        self._fit()
        self.show_loading()

    def show_placeholder(self) -> None:
        self.hide_loading()
        self._has_video = False
        if self.video_item is not None:
            self.video_item.setVisible(False)
        if self.sr_surface is not None:
            self.sr_surface.hide()
            self.sr_surface.clear()
        self.overlay.set_placeholder(True)
        self.overlay.set_text("")
        self._sync_overlay()

    def refresh_theme(self) -> None:
        self.overlay.update()
        self.loading_overlay.update()

    # ---- 鼠标：单击切播放 / 暂停，双击切全屏 ----
    def _emit_click(self) -> None:
        self.clicked.emit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_timer.start()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class PlayerSeekBar(QWidget):
    """B 站风格进度条：细轨道、悬停加粗、时间气泡、点哪跳哪 / 拖动预览。

    书签以垂直刻度细条（Tick Mark）画在对应时间点，颜色取书签主标签颜色；
    鼠标悬浮到刻度上时高亮该刻度并发出 ``bookmark_hovered`` 供上层展示详情。
    """

    seek_requested = Signal(int)
    valueChanged = Signal(int)
    bookmark_hovered = Signal(object, float)
    chapter_hovered = Signal(object, float)

    PADDING = 5.0
    TRACK_Y_OFFSET = 9.0  # 轨道中心距控件底部
    MARKER_HIT = 6.0  # 鼠标离书签刻度多近算悬浮到刻度上（像素）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerSeek")
        self.setFixedHeight(30)
        self.setMinimumWidth(120)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._min = 0
        self._max = 0
        self._value = 0
        self._hover_x: float | None = None
        self._pressed = False
        self._bookmarks: list[dict] = []
        self._hover_bookmark: dict | None = None
        self._chapters: list[dict] = []
        self._hover_chapter: dict | None = None
        self.seek_step_ms = player_mod.SEEK_SECONDS_DEFAULT * 1000

    def set_seek_step_ms(self, milliseconds: int) -> None:
        self.seek_step_ms = max(1000, int(milliseconds))

    # ---- 数据接口（兼容旧 QSlider 调用习惯）----
    def minimum(self) -> int:
        return self._min

    def maximum(self) -> int:
        return self._max

    def value(self) -> int:
        return self._value

    def setRange(self, low: int, high: int) -> None:  # noqa: N802 - Qt 命名
        low = int(low)
        high = max(low, int(high))
        if low == self._min and high == self._max:
            return
        self._min, self._max = low, high
        self._value = max(low, min(high, self._value))
        self.update()

    def setValue(self, value: int) -> None:  # noqa: N802 - Qt 命名
        value = max(self._min, min(self._max, int(value)))
        if value == self._value:
            return
        self._value = value
        self.valueChanged.emit(value)
        self.update()

    def isSliderDown(self) -> bool:  # noqa: N802 - Qt 命名
        return self._pressed

    @property
    def hover_x(self) -> float | None:
        return self._hover_x

    # ---- 书签刻度 ----
    def set_bookmarks(self, bookmarks: list[dict] | None) -> None:
        self._bookmarks = [dict(item) for item in (bookmarks or [])]
        if self._hover_bookmark is not None:
            current_id = str(self._hover_bookmark.get("id") or "")
            found = next(
                (item for item in self._bookmarks if str(item.get("id") or "") == current_id),
                None,
            )
            if found is None:
                self._hover_bookmark = None
                self.bookmark_hovered.emit(None, 0.0)
        self.update()

    def bookmarks(self) -> list[dict]:
        return [dict(item) for item in self._bookmarks]

    @property
    def hover_bookmark(self) -> dict | None:
        return self._hover_bookmark

    def marker_x(self, position_ms: float) -> float | None:
        """书签时间点对应的刻度中心 x 坐标；进度条尚未加载时长时返回 None。"""
        span = self._max - self._min
        if span <= 0:
            return None
        rect = self._track_rect(3.0)
        ratio = max(0.0, min(1.0, (float(position_ms) - self._min) / span))
        return rect.left() + rect.width() * ratio

    def bookmark_at(self, x: float) -> dict | None:
        """返回离 x 最近且在命中范围内的书签刻度。"""
        if self._max <= self._min or not self._bookmarks:
            return None
        best: dict | None = None
        best_dist = self.MARKER_HIT
        for item in self._bookmarks:
            try:
                position = float(item.get("position_ms") or 0)
            except (TypeError, ValueError):
                continue
            mx = self.marker_x(position)
            if mx is None:
                continue
            dist = abs(float(x) - mx)
            if dist <= self.MARKER_HIT and (best is None or dist < best_dist):
                best = item
                best_dist = dist
        return best

    def _set_hover_bookmark(self, mark: dict | None, x: float | None = None) -> None:
        old_id = str((self._hover_bookmark or {}).get("id") or "")
        new_id = str((mark or {}).get("id") or "")
        had = self._hover_bookmark is not None
        if old_id == new_id and had == (mark is not None):
            return
        self._hover_bookmark = mark
        if mark is None:
            self.bookmark_hovered.emit(None, 0.0)
            return
        try:
            position = float(mark.get("position_ms") or 0)
        except (TypeError, ValueError):
            position = 0.0
        anchor = self.marker_x(position)
        self.bookmark_hovered.emit(mark, float(x if x is not None else (anchor or 0.0)))

    # ---- 内置章节刻度 ----
    def set_chapters(self, chapters: list[dict] | None) -> None:
        self._chapters = [dict(item) for item in (chapters or [])]
        if self._hover_chapter is not None:
            old_key = self._chapter_key(self._hover_chapter)
            if old_key not in {self._chapter_key(item) for item in self._chapters}:
                self._hover_chapter = None
                self.chapter_hovered.emit(None, 0.0)
        self.update()

    def chapters(self) -> list[dict]:
        return [dict(item) for item in self._chapters]

    @property
    def hover_chapter(self) -> dict | None:
        return self._hover_chapter

    @staticmethod
    def _chapter_key(mark: dict | None) -> tuple | None:
        if mark is None:
            return None
        try:
            position = int(float(mark.get("position_ms") or 0))
        except (TypeError, ValueError):
            position = 0
        return (position, str(mark.get("title") or ""))

    def chapter_at(self, x: float) -> dict | None:
        """返回离 x 最近且在命中范围内的章节刻度。"""
        if self._max <= self._min or not self._chapters:
            return None
        best: dict | None = None
        best_dist = self.MARKER_HIT
        for item in self._chapters:
            try:
                position = float(item.get("position_ms") or 0)
            except (TypeError, ValueError):
                continue
            mx = self.marker_x(position)
            if mx is None:
                continue
            dist = abs(float(x) - mx)
            if dist <= self.MARKER_HIT and (best is None or dist < best_dist):
                best = item
                best_dist = dist
        return best

    def _set_hover_chapter(self, mark: dict | None, x: float | None = None) -> None:
        if self._chapter_key(self._hover_chapter) == self._chapter_key(mark):
            return
        self._hover_chapter = mark
        if mark is None:
            self.chapter_hovered.emit(None, 0.0)
            return
        try:
            position = float(mark.get("position_ms") or 0)
        except (TypeError, ValueError):
            position = 0.0
        anchor = self.marker_x(position)
        self.chapter_hovered.emit(mark, float(x if x is not None else (anchor or 0.0)))

    # ---- 几何 ----
    def _track_rect(self, thickness: float) -> QRectF:
        width = max(1.0, self.width() - 2 * self.PADDING)
        cy = self.height() - self.TRACK_Y_OFFSET
        return QRectF(self.PADDING, cy - thickness / 2.0, width, thickness)

    def _ratio(self) -> float:
        span = self._max - self._min
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (self._value - self._min) / span))

    def _value_at(self, x: float) -> int:
        span = self._max - self._min
        if span <= 0:
            return self._min
        width = max(1.0, self.width() - 2 * self.PADDING)
        ratio = max(0.0, min(1.0, (x - self.PADDING) / width))
        return int(round(self._min + ratio * span))

    def _clamp_x(self, x: float) -> float:
        return max(0.0, min(float(self.width()), float(x)))

    def preview_text(self) -> str:
        """悬停 / 拖动时气泡里的时间文字（无悬停时按当前进度）。"""
        if self._hover_x is not None and self._max > self._min:
            return player_mod.format_ms(self._value_at(self._hover_x))
        return player_mod.format_ms(self._value)

    # ---- 绘制 ----
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        active = self._pressed or self._hover_x is not None
        thickness = 5.0 if active else 3.0
        rect = self._track_rect(thickness)
        enabled = self.isEnabled()

        # 轨道
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(255, 255, 255, 76 if enabled else 36)
        )
        painter.drawRoundedRect(rect, thickness / 2.0, thickness / 2.0)

        # 已播放部分
        ratio = self._ratio()
        if ratio > 0.0 and enabled:
            fill_w = max(thickness, rect.width() * ratio)
            fill = QRectF(rect.left(), rect.top(), fill_w, rect.height())
            painter.setBrush(QColor(HUD_ACCENT))
            painter.drawRoundedRect(fill, thickness / 2.0, thickness / 2.0)

        # 书签刻度（垂直细条，颜色取主标签色）
        if enabled and self._bookmarks:
            self._paint_bookmarks(painter, rect)
        # 内置章节刻度（轨道下方的白色小圆点）
        if enabled and self._chapters:
            self._paint_chapters(painter, rect, thickness)

        # 悬停 / 拖动：时间气泡 + 当前位置圆点（悬浮到书签 / 章节刻度上时改由详情浮层展示）
        if (
            enabled
            and self._hover_x is not None
            and self._max > self._min
            and self._hover_bookmark is None
            and self._hover_chapter is None
        ):
            self._paint_preview(painter, rect)
        if enabled and active:
            cy = rect.center().y()
            hx = rect.left() + rect.width() * ratio
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 255))
            painter.drawEllipse(QPointF(hx, cy), 5.5, 5.5)
        painter.end()

    def _paint_bookmarks(self, painter: QPainter, track: QRectF) -> None:
        """在进度条上画书签刻度：垂直细条 Tick Mark，颜色取主标签颜色。"""
        cy = track.center().y()
        top = cy - 8.0
        bottom = cy + 5.0
        hovered_id = str((self._hover_bookmark or {}).get("id") or "")
        for item in self._bookmarks:
            try:
                position = float(item.get("position_ms") or 0)
            except (TypeError, ValueError):
                continue
            mx = self.marker_x(position)
            if mx is None:
                continue
            color = QColor(str(item.get("primary_color") or "#9E9E9E"))
            if not color.isValid():
                color = QColor("#9E9E9E")
            hovered = bool(hovered_id) and str(item.get("id") or "") == hovered_id
            width = 5.0 if hovered else 3.4
            if hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 235))
                painter.drawRoundedRect(
                    QRectF(mx - width / 2.0 - 1.4, top - 1.6, width + 2.8, bottom - top + 3.2),
                    3.2,
                    3.2,
                )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(mx - width / 2.0, top, width, bottom - top), width / 2.0, width / 2.0
            )

    def _paint_chapters(self, painter: QPainter, track: QRectF, thickness: float) -> None:
        """在进度条轨道下方画内置章节刻度：白色小圆点，悬浮时放大加亮。"""
        cy = track.center().y()
        base = cy + max(thickness / 2.0, 1.5) + 1.4
        hovered_key = self._chapter_key(self._hover_chapter)
        for item in self._chapters:
            try:
                position = float(item.get("position_ms") or 0)
            except (TypeError, ValueError):
                continue
            mx = self.marker_x(position)
            if mx is None:
                continue
            hovered = hovered_key is not None and self._chapter_key(item) == hovered_key
            width = 4.0 if hovered else 3.0
            height = 5.2 if hovered else 4.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(
                QColor(255, 255, 255, 255) if hovered else QColor(255, 255, 255, 225)
            )
            painter.drawRoundedRect(
                QRectF(mx - width / 2.0, base, width, height), width / 2.0, width / 2.0
            )

    def _paint_preview(self, painter: QPainter, track: QRectF) -> None:
        assert self._hover_x is not None
        text = self.preview_text()
        font = theme.ui_font(10.5, 600, mono=True)
        fm = QFontMetrics(font)
        pill_w = max(34.0, fm.horizontalAdvance(text) + 14.0)
        pill_h = 18.0
        cx = max(pill_w / 2.0, min(self.width() - pill_w / 2.0, self._hover_x))
        pill = QRectF(cx - pill_w / 2.0, 0.0, pill_w, pill_h)
        path = QPainterPath()
        path.addRoundedRect(pill, 5.0, 5.0)
        # 气泡用深色不透明底 + 纯白文字，避免与浅色前景 / 背景融在一起
        painter.fillPath(path, QColor(10, 15, 21, 236))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
        painter.drawPath(path)

        # 气泡下方小三角指向轨道
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(10, 15, 21, 236))
        tip_x = max(pill.left() + 8.0, min(pill.right() - 8.0, self._hover_x))
        triangle = QPolygonF(
            [
                QPointF(tip_x - 4.0, pill.bottom() - 0.5),
                QPointF(tip_x + 4.0, pill.bottom() - 0.5),
                QPointF(tip_x, min(track.center().y() - 2.5, pill.bottom() + 4.5)),
            ]
        )
        painter.drawPolygon(triangle)

        painter.setFont(font)
        painter.setPen(QColor(HUD_TEXT))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)

    # ---- 鼠标 / 键盘 ----
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._max > self._min
            and self.isEnabled()
        ):
            self._pressed = True
            self._hover_x = self._clamp_x(event.position().x())
            self._set_hover_bookmark(None)
            self._set_hover_chapter(None)
            self.setValue(self._value_at(self._hover_x))
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._max > self._min and self.isEnabled():
            self._hover_x = self._clamp_x(event.position().x())
            if self._pressed:
                self._set_hover_bookmark(None)
                self._set_hover_chapter(None)
                self.setValue(self._value_at(self._hover_x))
            else:
                mark = self.bookmark_at(self._hover_x)
                if mark is not None:
                    self._set_hover_chapter(None)
                    self._set_hover_bookmark(mark, self._hover_x)
                else:
                    self._set_hover_bookmark(None)
                    self._set_hover_chapter(
                        self.chapter_at(self._hover_x), self._hover_x
                    )
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._pressed and event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self._hover_x = self._clamp_x(event.position().x())
            self._set_hover_chapter(None)
            self.setValue(self._value_at(self._hover_x))
            self.update()
            self.seek_requested.emit(self._value)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._pressed:
            self._hover_x = None
            self._set_hover_bookmark(None)
            self._set_hover_chapter(None)
            self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        step = max(
            1000,
            int(getattr(self, "seek_step_ms", player_mod.SEEK_SECONDS_DEFAULT * 1000)),
        )
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.setValue(self._value - step)
            self.seek_requested.emit(self._value)
        elif key == Qt.Key.Key_Right:
            self.setValue(self._value + step)
            self.seek_requested.emit(self._value)
        elif key == Qt.Key.Key_Home:
            self.setValue(self._min)
            self.seek_requested.emit(self._value)
        elif key == Qt.Key.Key_End:
            self.setValue(self._max)
            self.seek_requested.emit(self._value)
        else:
            super().keyPressEvent(event)


_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def _player_icon(kind: str, color: QColor, size: int = 15) -> QIcon:
    """按当前文字色现画一个小线性图标（播放 / 暂停 / 全屏 / 选集…）。"""
    color_name = color.name(QColor.NameFormat.HexArgb)
    key = (kind, color_name, int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    edge = max(8, int(size)) * 2
    pix = QPixmap(edge, edge)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    unit = edge / 16.0
    painter.scale(unit, unit)
    pen = QPen(color, 1.9)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "play":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF([QPointF(4.2, 2.6), QPointF(13.4, 8.0), QPointF(4.2, 13.4)])
        )
    elif kind == "pause":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(4.0, 3.0, 2.8, 10.0), 1.0, 1.0)
        painter.drawRoundedRect(QRectF(9.2, 3.0, 2.8, 10.0), 1.0, 1.0)
    elif kind == "stop":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(3.8, 3.8, 8.4, 8.4), 1.6, 1.6)
    elif kind == "prev":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(3.2, 3.4, 1.9, 9.2), 0.9, 0.9)
        painter.drawPolygon(
            QPolygonF([QPointF(12.8, 3.4), QPointF(6.2, 8.0), QPointF(12.8, 12.6)])
        )
    elif kind == "next":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF([QPointF(3.2, 3.4), QPointF(9.8, 8.0), QPointF(3.2, 12.6)])
        )
        painter.drawRoundedRect(QRectF(10.9, 3.4, 1.9, 9.2), 0.9, 0.9)
    elif kind == "fullscreen":
        for points in (
            ((2.8, 6.2), (2.8, 2.8), (6.2, 2.8)),
            ((9.8, 2.8), (13.2, 2.8), (13.2, 6.2)),
            ((13.2, 9.8), (13.2, 13.2), (9.8, 13.2)),
            ((6.2, 13.2), (2.8, 13.2), (2.8, 9.8)),
        ):
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
    elif kind == "fullscreen_exit":
        for points in (
            ((5.6, 2.8), (5.6, 5.6), (2.8, 5.6)),
            ((10.4, 2.8), (10.4, 5.6), (13.2, 5.6)),
            ((13.2, 10.4), (10.4, 10.4), (10.4, 13.2)),
            ((2.8, 10.4), (5.6, 10.4), (5.6, 13.2)),
        ):
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
    elif kind == "volume":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(2.2, 6.2),
                    QPointF(4.8, 6.2),
                    QPointF(8.0, 3.4),
                    QPointF(8.0, 12.6),
                    QPointF(4.8, 9.8),
                    QPointF(2.2, 9.8),
                ]
            )
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(7.2, 5.0, 5.0, 6.0), -55 * 16, 110 * 16)
        painter.drawArc(QRectF(6.2, 2.8, 8.4, 10.4), -48 * 16, 96 * 16)
    elif kind == "mute":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(2.0, 6.2),
                    QPointF(4.4, 6.2),
                    QPointF(7.4, 3.6),
                    QPointF(7.4, 12.4),
                    QPointF(4.4, 9.8),
                    QPointF(2.0, 9.8),
                ]
            )
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(10.0, 5.8), QPointF(14.0, 10.2))
        painter.drawLine(QPointF(14.0, 5.8), QPointF(10.0, 10.2))
    elif kind == "list":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for y in (4.0, 8.0, 12.0):
            painter.drawEllipse(QPointF(3.1, y), 1.05, 1.05)
        painter.setPen(pen)
        for y in (4.0, 8.0, 12.0):
            painter.drawLine(QPointF(6.4, y), QPointF(13.6, y))
    elif kind == "bookmark":
        painter.drawPolyline(
            QPolygonF(
                [
                    QPointF(4.2, 2.8),
                    QPointF(11.8, 2.8),
                    QPointF(11.8, 13.6),
                    QPointF(8.0, 10.8),
                    QPointF(4.2, 13.6),
                    QPointF(4.2, 2.8),
                ]
            )
        )
    elif kind == "chapter":
        # 小旗子：竖杆 + 三角旗面，和书签丝带图标区分开
        painter.drawLine(QPointF(4.4, 2.8), QPointF(4.4, 13.4))
        painter.drawPolyline(
            QPolygonF(
                [
                    QPointF(4.4, 3.2),
                    QPointF(12.2, 5.6),
                    QPointF(4.4, 8.0),
                ]
            )
        )
    elif kind == "check":
        check_pen = QPen(
            color,
            2.0,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(check_pen)
        painter.drawPolyline(
            QPolygonF([QPointF(3.0, 8.4), QPointF(6.6, 12.0), QPointF(13.0, 4.6)])
        )
    elif kind == "close":
        painter.drawLine(QPointF(4.0, 4.0), QPointF(12.0, 12.0))
        painter.drawLine(QPointF(12.0, 4.0), QPointF(4.0, 12.0))
    painter.end()
    icon = QIcon(pix)
    _ICON_CACHE[key] = icon
    return icon


class CenterPlayButton(QPushButton):
    """暂停时画面中央的大号圆形播放键（B 站式）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerCenterPlay")
        self.setFixedSize(64, 64)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip("播放 / 暂停（空格）")
        self._hover = False

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        circle = QRectF(2.0, 2.0, 60.0, 60.0)
        painter.setPen(QPen(QColor(255, 255, 255, 96 if self._hover else 62), 1.3))
        painter.setBrush(QColor(14, 21, 29, 224 if self._hover else 188))
        painter.drawEllipse(circle)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(HUD_TEXT))
        tip = 3.0 if self._hover else 2.0
        painter.drawPolygon(
            QPolygonF(
                [
                    QPointF(26.5, 20.0 - tip),
                    QPointF(45.0 + tip, 32.0),
                    QPointF(26.5, 44.0 + tip),
                ]
            )
        )
        painter.end()


class HudLayer(QWidget):
    """视频内的渐变悬浮层：顶部标题层向下淡出，底部控制层向上淡出。"""

    def __init__(self, parent: QWidget | None = None, *, top: bool) -> None:
        super().__init__(parent)
        self._top = top
        self._radius = HUD_RADIUS
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setMouseTracking(True)

    def set_corner_radius(self, radius: float) -> None:
        radius = max(0.0, float(radius))
        if abs(radius - self._radius) > 0.01:
            self._radius = radius
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        gradient = QLinearGradient(0.0, 0.0, 0.0, max(1.0, rect.height()))
        if self._top:
            gradient.setColorAt(0.0, QColor(0, 0, 0, 164))
            gradient.setColorAt(0.55, QColor(0, 0, 0, 78))
            gradient.setColorAt(1.0, QColor(0, 0, 0, 0))
        else:
            gradient.setColorAt(0.0, QColor(0, 0, 0, 0))
            gradient.setColorAt(0.34, QColor(0, 0, 0, 96))
            gradient.setColorAt(0.68, QColor(0, 0, 0, 190))
            gradient.setColorAt(1.0, QColor(0, 0, 0, 228))
        path = QPainterPath()
        if self._radius > 0.01:
            path.addRoundedRect(rect, self._radius, self._radius)
        else:
            path.addRect(rect)
        painter.fillPath(path, gradient)
        painter.end()

    # 渐变空白处点击不要穿透到视频触发暂停
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()


class HudPopup(QFrame):
    """视频内弹层的公共外壳：深色半透明圆角卡片，吞掉自身区域的点击。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()


class HudMenu(HudPopup):
    """字幕 / 倍速的小弹出菜单：当前项用青绿勾标出。"""

    chosen = Signal(int)

    def __init__(self, parent: QWidget | None = None, *, width: int = 180) -> None:
        super().__init__(parent)
        self._width = int(width)
        self.setFixedWidth(self._width)
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(6, 6, 6, 6)
        self._box.setSpacing(1)
        self._buttons: list[QPushButton] = []
        self._check_icon = _player_icon("check", QColor(HUD_ACCENT), 13)
        blank = QPixmap(13, 13)
        blank.fill(Qt.GlobalColor.transparent)
        self._blank_icon = QIcon(blank)
        self._current = -1

    def set_items(
        self, labels: list[str], current: int = -1, *, hint: str = ""
    ) -> None:
        while self._box.count():
            item = self._box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._buttons = []
        for index, label in enumerate(labels):
            button = QPushButton(str(label), self)
            button.setObjectName("playerMenuItem")
            button.setFixedHeight(30)
            button.setIconSize(QSize(13, 13))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet("text-align: left;")
            button.clicked.connect(
                lambda _checked=False, idx=index: self.chosen.emit(idx)
            )
            self._box.addWidget(button)
            self._buttons.append(button)
        if hint:
            note = QLabel(hint, self)
            note.setObjectName("playerMenuHint")
            note.setWordWrap(True)
            note.setFixedWidth(self._width - 14)
            self._box.addWidget(note)
        self.set_current(current)
        self.adjustSize()

    def set_current(self, current: int) -> None:
        self._current = int(current)
        for index, button in enumerate(self._buttons):
            selected = index == self._current
            button.setProperty("current", selected)
            button.setIcon(self._check_icon if selected else self._blank_icon)
            button.style().unpolish(button)
            button.style().polish(button)
        self.adjustSize()

    def item_labels(self) -> list[str]:
        return [button.text() for button in self._buttons]


class EpisodePanel(HudPopup):
    """选集面板：B 站右侧浮层，网格列出各集并带「跳到第 N 集」跳转。"""

    episode_chosen = Signal(int)
    jump_requested = Signal(int)
    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cols = 3
        self._buttons: list[QPushButton] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(8)

        # ---- 标题行 ----
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.title_label = QLabel("选集", self)
        self.title_label.setObjectName("playerPanelTitle")
        self.count_label = QLabel("0 / 0", self)
        self.count_label.setObjectName("playerPanelCount")
        self.close_btn = QPushButton(self)
        self.close_btn.setObjectName("playerCloseBtn")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setIcon(_player_icon("close", QColor(HUD_TEXT), 11))
        self.close_btn.setIconSize(QSize(11, 11))
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("关闭选集")
        self.close_btn.clicked.connect(self.close_requested)
        header.addWidget(self.title_label)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.close_btn)
        box.addLayout(header)

        # ---- 集数网格（可滚动）----
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("playerEpisodeScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._wrap = QWidget()
        self._wrap.setObjectName("playerEpisodeWrap")
        self._grid = QGridLayout(self._wrap)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(EPISODE_ITEM_GAP)
        self._grid.setVerticalSpacing(EPISODE_ITEM_GAP)
        self.scroll.setWidget(self._wrap)
        box.addWidget(self.scroll)

        # ---- 底部：输入集序号跳转 ----
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(7)
        caption = QLabel("跳到", self)
        caption.setObjectName("playerFooterCaption")
        self.jump_spin = QSpinBox(self)
        self.jump_spin.setObjectName("playerJumpSpin")
        self.jump_spin.setRange(1, 1)
        self.jump_spin.setFixedSize(56, 28)
        self.jump_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.jump_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.jump_spin.setToolTip("输入集序号后回车，或点「跳转」")
        self.jump_btn = QPushButton("跳转", self)
        self.jump_btn.setObjectName("playerJumpBtn")
        self.jump_btn.setFixedSize(52, 28)
        self.jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_btn.setToolTip("跳到输入的集序号")
        footer.addWidget(caption)
        footer.addWidget(self.jump_spin)
        footer.addWidget(self.jump_btn)
        footer.addStretch(1)
        box.addLayout(footer)

    # ---- 集数网格 ----
    @staticmethod
    def columns_for(count: int) -> int:
        if count <= 2:
            return max(1, count)
        if count <= 6:
            return 3
        return 4

    def set_episodes(self, episodes: list[dict], current: int) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for button in self._buttons:
            self._group.removeButton(button)
        self._buttons = []
        count = len(episodes)
        self._cols = self.columns_for(count)
        for col in range(4):
            self._grid.setColumnStretch(col, 1 if col < self._cols else 0)
        for index, item in enumerate(episodes):
            label = str(item.get("label") or "").strip() or f"{index + 1:02d}"
            name = str(item.get("name") or "")
            button = QPushButton(label, self._wrap)
            button.setObjectName("playerEpisodeItem")
            button.setCheckable(True)
            button.setFixedHeight(EPISODE_ITEM_H)
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(name or label)
            button.clicked.connect(
                lambda _checked=False, idx=index: self.episode_chosen.emit(idx)
            )
            self._group.addButton(button, index)
            self._buttons.append(button)
            self._grid.addWidget(button, index // self._cols, index % self._cols)
        self.set_current(current)

    def set_current(self, current: int) -> None:
        for index, button in enumerate(self._buttons):
            button.setChecked(index == current)

    def set_jump(self, count: int, current: int, enabled: bool) -> None:
        self.jump_spin.blockSignals(True)
        try:
            self.jump_spin.setRange(1, max(1, count))
            if current >= 0:
                self.jump_spin.setValue(current + 1)
        finally:
            self.jump_spin.blockSignals(False)
        self.jump_spin.setEnabled(enabled)
        self.jump_btn.setEnabled(enabled)

    def rows(self) -> int:
        count = len(self._buttons)
        if count <= 0:
            return 1
        return int(math.ceil(count / max(1, self._cols)))

    def ideal_scroll_height(self) -> int:
        visible = max(1, min(self.rows(), 5))
        return visible * EPISODE_ITEM_H + (visible - 1) * EPISODE_ITEM_GAP + 4

    def apply_geometry(self, width: int, scroll_height: int) -> None:
        height = EPISODE_PANEL_CHROME_H + int(scroll_height)
        self.setFixedWidth(int(width))
        self.scroll.setFixedHeight(int(scroll_height))
        self.setFixedHeight(height)

    def ensure_current_visible(self) -> None:
        for index, button in enumerate(self._buttons):
            if button.isChecked():
                self.scroll.ensureWidgetVisible(button, 0, 10)
                return


class BookmarkTooltip(QFrame):
    """进度条书签刻度的悬停详情浮层：时间点、全部标签（带颜色）与说明备注。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("playerBookmarkTip")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setMaximumWidth(340)
        self.setStyleSheet(
            """
QFrame#playerBookmarkTip {
    background: rgba(11, 17, 25, 0.97);
    border: 1px solid rgba(255, 255, 255, 0.20);
    border-radius: 8px;
}
QLabel {
    background: transparent;
    color: #EEF5FB;
    font-size: 11.5px;
}
"""
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(5)
        self.meta_label = QLabel(self)
        self.meta_label.setStyleSheet("color: #9FB4C8; font-size: 11px;")
        self.tags_label = QLabel(self)
        self.tags_label.setTextFormat(Qt.TextFormat.RichText)
        self.tags_label.setWordWrap(True)
        self.tags_label.setStyleSheet("font-size: 11.5px;")
        self.note_label = QLabel(self)
        self.note_label.setWordWrap(True)
        self.note_label.setStyleSheet("color: #DCE8F2; font-size: 11.5px;")
        layout.addWidget(self.meta_label)
        layout.addWidget(self.tags_label)
        layout.addWidget(self.note_label)

    def set_bookmark(self, bookmark: dict) -> None:
        self.tags_label.setVisible(True)
        self.note_label.setVisible(True)
        anime = html.escape(str(bookmark.get("anime") or "").strip())
        season = html.escape(str(bookmark.get("season") or "").strip())
        episode = html.escape(str(bookmark.get("episode") or "").strip())
        clock = html.escape(
            str(bookmark.get("clock_text") or bookmarks_mod.format_clock(bookmark.get("position_ms")))
        )
        meta_bits = [bit for bit in (anime, season, episode) if bit]
        meta_bits.append(
            f"<span style='font-family: Consolas, monospace; color: #FFFFFF; font-weight: 600;'>{clock}</span>"
        )
        self.meta_label.setText(" · ".join(meta_bits))

        chips: list[str] = []
        for item in bookmark.get("tag_items") or []:
            name = html.escape(str(item.get("name") or ""))
            color = html.escape(str(item.get("color") or bookmarks_mod.DEFAULT_TAG_COLOR))
            ink = html.escape(str(item.get("ink") or bookmarks_mod.contrast_ink(color)))
            prefix = "★ " if item.get("primary") else ""
            chips.append(
                f"<span style='background-color: {color}; color: {ink}; "
                f"font-weight: 600;'>&nbsp;{prefix}{name}&nbsp;</span>"
            )
        self.tags_label.setText("&nbsp; ".join(chips) if chips else "（无标签）")

        note = str(bookmark.get("note") or "").strip()
        if note:
            self.note_label.setText("备注：" + html.escape(note).replace("\n", "<br>"))
        else:
            self.note_label.setText("<span style='color: #7F93A7;'>备注：（无）</span>")
        self.adjustSize()

    def set_chapter(self, chapter: dict) -> None:
        """内置章节刻度的悬停详情：只显示章节名与起点时间。"""
        title = html.escape(str(chapter.get("title") or "未命名章节"))
        clock = html.escape(
            str(
                chapter.get("clock_text")
                or bookmarks_mod.format_clock(chapter.get("position_ms"))
            )
        )
        self.meta_label.setText(
            f"<span style='color: #FFFFFF; font-weight: 600;'>{title}</span>"
            f" · <span style='font-family: Consolas, monospace; color: #FFFFFF; "
            f"font-weight: 600;'>{clock}</span>"
        )
        self.tags_label.setVisible(False)
        self.note_label.setVisible(False)
        self.adjustSize()


class PlayerView(QWidget):
    """内置播放页：整页只有视频画布 + 悬浮在视频内的 B 站式控件层。"""

    fullscreen_requested = Signal(bool)
    playback_state_changed = Signal(str)
    tab_title_changed = Signal(str, str)
    # 播放页 → 主窗口：视频切换（记录上次播放集数 / 观看历史）与进度更新
    video_changed = Signal(str, str)
    progress_changed = Signal(str, int, int)
    # 播放页内新增 / 修改书签后发出，主窗口转发给书签管理页并刷新其它播放页
    bookmarks_changed = Signal()

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
        *,
        bookmarks: bookmarks_mod.BookmarkStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.console = console
        self.cfg = cfg
        self.bookmarks = (
            bookmarks if bookmarks is not None else bookmarks_mod.BookmarkStore(cfg=cfg)
        )
        self._work_meta: dict = {}
        self._force_start_ms: int | None = None
        self._pending_forced = False
        self._available = QMediaPlayer is not None
        self._video_path: Path | None = None
        self._sub_paths: list[Path] = []  # 同目录外挂字幕文件（按优先级排好）
        self._embedded_tracks: list[player_mod.SubtitleTrack] = []  # 容器内嵌字幕轨（文本 + PGS）
        self._embedded_errors: list[player_mod.SubtitleTrack] = []  # 无法显示的图形字幕等
        # 0 = 关闭字幕；1..len(_sub_paths) = 外挂字幕；之后接内嵌字幕
        self._sub_choice = 0
        self._track: player_mod.SubtitleTrack | None = None
        self._cached_image_cue: player_mod.ImageCue | None = None
        self._cached_image: QImage | None = None
        self._duration_ms = 0
        self._video_size: tuple[int, int] = (0, 0)
        self._last_dir = ""
        self._updating_slider = False
        self._sub_status_text = ""
        self._sub_status_tone = "muted"
        self._play_state = "idle"
        self._loading = False
        self._fullscreen_ui = False
        self._work_title = ""
        self._work_id = ""
        self._episodes: list[dict] = []
        self._episode_index = -1
        self._chapters: list[mkv_mod.Chapter] = []
        self._pending_resume_ms = 0
        self._resume_applied = True
        self._closed = False
        self._syncing_episode_ui = False
        # 字幕加载全部在后台线程做：代际号 + 取消标志防止慢盘扫描阻塞界面或旧结果回写
        self._load_gen = 0
        self._sub_cancel = threading.Event()
        self._sub_tasks: list[Task] = []
        self._sub_user_choice = False
        self._sub_auto = False
        self._tab_title = "视频播放"
        self._speed = 1.0
        self._hud_visible = False
        self._popup_kind = ""
        # 超分辨率：模式（off / efficiency / quality）与实际是否走 QVideoSink 输出
        self._sr_mode = superres.normalize_mode(
            getattr(cfg, "player_super_resolution", superres.DEFAULT_MODE)
        )
        self._sr_active = False
        self._use_sink = False
        self._video_sink = None
        self._sr_frames_received = 0
        self._sr_last_size = (0, 0)
        # 实时补帧：模式、目标帧率与帧节奏（QVideoFrame PTS 驱动）
        self._fg_mode = framegen.normalize_mode(
            getattr(cfg, "player_frame_gen", framegen.DEFAULT_MODE)
        )
        self._fg_fps = framegen.normalize_fps(
            getattr(cfg, "player_frame_gen_fps", framegen.DEFAULT_FPS)
        )
        self._fg_active = False
        self._fg_pacer = framegen.FramePacer(self._fg_fps, self._speed)
        self._fg_timer = QTimer(self)
        self._fg_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._fg_timer.timeout.connect(self._on_fg_tick)
        self._fg_prev_image: QImage | None = None
        self._fg_cur_image: QImage | None = None
        self._fg_pair_active = False
        # 字幕动画时钟：以播放器上报的位置为基准，帧间用单调时钟插值，避免跟着 50ms 轮询卡顿
        self._sub_clock_ms = 0
        self._sub_clock_time = 0.0
        self._sub_frame_animated = False
        self._sub_anim_timer = QTimer(self)
        self._sub_anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._sub_anim_timer.setInterval(SUB_ANIM_MS)
        self._sub_anim_timer.timeout.connect(self._on_sub_anim_tick)

        self._build_ui()
        self.seek_slider.set_seek_step_ms(self._seek_step_ms())
        self._apply_style()
        self._set_sub_status("同名字幕：未检测", "muted")
        # 快捷键 T：弹出「添加书签」窗口（焦点在播放页及其子控件时生效，弹窗输入时不抢占）
        self._bookmark_shortcut = QShortcut(QKeySequence("T"), self)
        self._bookmark_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._bookmark_shortcut.activated.connect(self.open_bookmark_dialog)

        # ---- 播放后端 ----
        self.player = None
        self.audio = None
        self._tick = QTimer(self)
        self._tick.setInterval(POLL_MS)
        self._tick.timeout.connect(self._on_tick)
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.setInterval(HUD_HIDE_MS)
        self._hud_timer.timeout.connect(self._maybe_hide_hud)
        # 续播跳转要等播放后端真正开始出帧后再 setPosition，否则会被忽略
        self._resume_timer = QTimer(self)
        self._resume_timer.setSingleShot(True)
        self._resume_timer.setInterval(80)
        self._resume_timer.timeout.connect(self._apply_pending_resume)
        # 兜底：极端情况下媒体后端没有给出可用的就绪信号，也不能一直停在加载画面
        self._loading_guard = QTimer(self)
        self._loading_guard.setSingleShot(True)
        self._loading_guard.setInterval(LOADING_GUARD_MS)
        self._loading_guard.timeout.connect(self._finish_loading)
        if self._available:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(self.volume_slider.value() / 100.0)
            self.player.setAudioOutput(self.audio)
            if self.video.video_item is not None:
                self.player.setVideoOutput(self.video.video_item)
            self.player.positionChanged.connect(self._on_position_changed)
            self.player.durationChanged.connect(self._on_duration_changed)
            self.player.playbackStateChanged.connect(self._on_state_changed)
            self.player.mediaStatusChanged.connect(self._on_media_status_changed)
            self.player.errorOccurred.connect(self._on_error)
            self.player.metaDataChanged.connect(self._on_metadata_changed)
            self.player.setPlaybackRate(self._speed)
            if QVideoSink is not None and self.video.sr_surface is not None:
                self._video_sink = QVideoSink(self)
                self._video_sink.videoFrameChanged.connect(self._on_video_frame)
        else:
            self.video.show_placeholder()
            self.video.overlay.set_placeholder(
                True,
                "当前环境缺少 QtMultimedia",
                f"无法使用内置播放器：{_MULTIMEDIA_ERROR}",
            )
            self._set_controls_enabled(False)
            self.info_label.setText("QtMultimedia 不可用")
        self._apply_sr_pipeline()
        self._set_hud_visible(True, force=True)
        self._refresh_play_button()
        self._sync_episode_controls()
        self._sync_chapter_controls()
        self._sync_subtitle_btn()
        self._update_title_label()

    # ------------------------------------------------------------------ 构建界面

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(16, 14, 16, 14)
        self._root_layout.setSpacing(0)

        # ---- 视频画布（占满整页）----
        self.video = VideoCanvas(self)
        self.video.native_size_changed.connect(self._on_video_size_changed)
        self.video.double_clicked.connect(self._toggle_fullscreen)
        self.video.clicked.connect(self._on_video_clicked)
        self.video.sr_notice.connect(self._on_sr_notice)
        self._root_layout.addWidget(
            self.video, 1, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
        )

        self._build_hud()
        self._layout_video()

    def _hud_button(
        self,
        parent: QWidget,
        *,
        size: int = 30,
        icon_kind: str | None = None,
        text: str | None = None,
        object_name: str = "playerHudBtn",
    ) -> QPushButton:
        button = QPushButton(parent)
        button.setObjectName(object_name)
        button.setFixedSize(size, size)
        button.setIconSize(QSize(size - 12, size - 12))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if icon_kind is not None:
            button.setIcon(_player_icon(icon_kind, QColor(HUD_TEXT), size - 12))
        if text is not None:
            button.setText(text)
        return button

    def _build_hud(self) -> None:
        viewport = self.video.viewport()

        # ---------------- 顶部：标题 / 集信息 / 字幕状态 ----------------
        self.top_hud = HudLayer(viewport, top=True)
        top_layout = QVBoxLayout(self.top_hud)
        top_layout.setContentsMargins(16, 12, 16, 8)
        top_layout.setSpacing(2)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self.title_label = QLabel("等待播放", self.top_hud)
        self.title_label.setObjectName("playerHudTitle")
        self.title_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.sub_status = QLabel(self.top_hud)
        self.sub_status.setObjectName("playerHudSub")
        self.sub_status.setTextFormat(Qt.TextFormat.RichText)
        self.sub_status.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.sub_status.setMaximumWidth(420)
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.sub_status, 0)

        self.info_label = QLabel("尚未打开视频", self.top_hud)
        self.info_label.setObjectName("playerHudMeta")
        self.info_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        top_layout.addLayout(title_row)
        top_layout.addWidget(self.info_label)

        # ---------------- 底部：进度条 + 主控制行 ----------------
        self.bottom_hud = HudLayer(viewport, top=False)
        self._bottom_layout = QVBoxLayout(self.bottom_hud)
        self._bottom_layout.setContentsMargins(16, 16, 16, 12)
        self._bottom_layout.setSpacing(0)

        self.seek_slider = PlayerSeekBar(self.bottom_hud)
        self.seek_slider.valueChanged.connect(self._on_slider_value_changed)
        self.seek_slider.seek_requested.connect(self._seek_to)
        self.seek_slider.bookmark_hovered.connect(self._on_bookmark_hovered)
        self.seek_slider.chapter_hovered.connect(self._on_chapter_hovered)
        self._bottom_layout.addWidget(self.seek_slider)
        # 进度条书签刻度的悬停详情浮层（在视频画布内，跟随书签刻度定位）
        self.bookmark_tip = BookmarkTooltip(viewport)
        self.bookmark_tip.hide()

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)

        # ---- 左侧：播放 / 上一集 / 下一集 / 时间 ----
        self.play_btn = self._hud_button(self.bottom_hud, size=30)
        self.play_btn.setIconSize(QSize(19, 19))
        self.play_btn.setToolTip("播放 / 暂停（空格）")
        self.play_btn.clicked.connect(self.play_pause)

        self.prev_ep_btn = self._hud_button(
            self.bottom_hud, size=30, icon_kind="prev"
        )
        self.prev_ep_btn.setToolTip("上一集（P）")
        self.prev_ep_btn.clicked.connect(self.previous_episode)

        self.next_ep_btn = self._hud_button(
            self.bottom_hud, size=30, icon_kind="next"
        )
        self.next_ep_btn.setToolTip("下一集（N）")
        self.next_ep_btn.clicked.connect(self.next_episode)

        self.time_label = QLabel("00:00 / 00:00", self.bottom_hud)
        self.time_label.setObjectName("playerHudTime")
        self.time_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.time_label.setMinimumWidth(96)

        row.addWidget(self.play_btn, 0)
        row.addSpacing(2)
        row.addWidget(self.prev_ep_btn, 0)
        row.addWidget(self.next_ep_btn, 0)
        row.addSpacing(6)
        row.addWidget(self.time_label, 0)
        row.addStretch(1)

        # ---- 右侧：书签 / 选集 / 字幕 / 倍速 / 音量 / 全屏 ----
        self.bookmark_btn = QPushButton("书签", self.bottom_hud)
        self.bookmark_btn.setObjectName("playerHudTextBtn")
        self.bookmark_btn.setFixedSize(62, 30)
        self.bookmark_btn.setIcon(_player_icon("bookmark", QColor(HUD_TEXT), 13))
        self.bookmark_btn.setIconSize(QSize(13, 13))
        self.bookmark_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bookmark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bookmark_btn.setToolTip("添加书签（快捷键 T）：记录当前时间点的标签与备注")
        self.bookmark_btn.clicked.connect(self.open_bookmark_dialog)

        self.episode_btn = QPushButton("选集", self.bottom_hud)
        self.episode_btn.setObjectName("playerHudTextBtn")
        self.episode_btn.setFixedSize(68, 30)
        self.episode_btn.setIcon(_player_icon("list", QColor(HUD_TEXT), 14))
        self.episode_btn.setIconSize(QSize(14, 14))
        self.episode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.episode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.episode_btn.setToolTip("展开选集 / 跳转集数（N 下一集 · P 上一集）")
        self.episode_btn.clicked.connect(self._toggle_episode_panel)

        self.chapter_btn = QPushButton("章节", self.bottom_hud)
        self.chapter_btn.setObjectName("playerHudTextBtn")
        self.chapter_btn.setFixedSize(62, 30)
        self.chapter_btn.setIcon(_player_icon("chapter", QColor(HUD_TEXT), 13))
        self.chapter_btn.setIconSize(QSize(13, 13))
        self.chapter_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chapter_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chapter_btn.setToolTip("内置章节（打开带章节的 MKV 后可用）")
        self.chapter_btn.clicked.connect(self._toggle_chapter_menu)

        self.subtitle_btn = QPushButton("字幕", self.bottom_hud)
        self.subtitle_btn.setObjectName("playerHudTextBtn")
        self.subtitle_btn.setFixedSize(54, 30)
        self.subtitle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.subtitle_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.subtitle_btn.setToolTip("外挂 / 内嵌字幕列表：默认优先同名字幕与简体中文 / ASS")
        self.subtitle_btn.clicked.connect(self._toggle_subtitle_menu)

        self.speed_btn = QPushButton("1.0x", self.bottom_hud)
        self.speed_btn.setObjectName("playerHudTextBtn")
        self.speed_btn.setFixedSize(54, 30)
        self.speed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speed_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.speed_btn.setToolTip("播放倍速（C 加速 / X 减速 / Z 重置）")
        self.speed_btn.clicked.connect(self._toggle_speed_menu)

        self.sr_btn = QPushButton("超分", self.bottom_hud)
        self.sr_btn.setObjectName("playerHudTextBtn")
        self.sr_btn.setFixedSize(68, 30)
        self.sr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sr_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sr_btn.setToolTip("超分辨率：禁用（点击切换 禁用 / 效率 / 画质）")
        self.sr_btn.clicked.connect(self._toggle_sr_menu)

        self.fg_btn = QPushButton("补帧", self.bottom_hud)
        self.fg_btn.setObjectName("playerHudTextBtn")
        self.fg_btn.setFixedSize(68, 30)
        self.fg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fg_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fg_btn.setToolTip("实时补帧：禁用（点击切换模式与目标帧率）")
        self.fg_btn.clicked.connect(self._toggle_fg_menu)

        self.mute_btn = self._hud_button(
            self.bottom_hud, size=30, icon_kind="volume"
        )
        self.mute_btn.setToolTip("静音 / 取消静音（M）")
        self.mute_btn.setCheckable(True)
        self.mute_btn.toggled.connect(self._on_mute_toggled)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal, self.bottom_hud)
        self.volume_slider.setObjectName("playerVolume")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedSize(66, 22)
        self.volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume_slider.setToolTip("音量（↑ / ↓）")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)

        self.fullscreen_btn = self._hud_button(
            self.bottom_hud,
            size=30,
            icon_kind="fullscreen",
        )
        self.fullscreen_btn.setToolTip("全屏播放（F11 / 双击画面）")
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)

        row.addWidget(self.bookmark_btn, 0)
        row.addWidget(self.episode_btn, 0)
        row.addWidget(self.chapter_btn, 0)
        row.addWidget(self.subtitle_btn, 0)
        row.addWidget(self.sr_btn, 0)
        row.addWidget(self.fg_btn, 0)
        row.addWidget(self.speed_btn, 0)
        row.addSpacing(4)
        row.addWidget(self.mute_btn, 0)
        row.addWidget(self.volume_slider, 0)
        row.addSpacing(2)
        row.addWidget(self.fullscreen_btn, 0)
        self._bottom_layout.addLayout(row)

        # ---------------- 中央大播放键 ----------------
        self.center_play_btn = CenterPlayButton(viewport)
        self.center_play_btn.clicked.connect(self.play_pause)
        self.center_play_btn.hide()

        # ---------------- 选集面板 ----------------
        self.episode_panel = EpisodePanel(viewport)
        self.episode_panel.episode_chosen.connect(self._on_episode_clicked)
        self.episode_panel.jump_requested.connect(self.jump_to_episode)
        self.episode_panel.close_requested.connect(self._close_popups)
        self.episode_panel.jump_spin.lineEdit().returnPressed.connect(
            self._jump_from_spin
        )
        self.episode_panel.jump_btn.clicked.connect(self._jump_from_spin)
        self.episode_count_label = self.episode_panel.count_label
        self.episode_jump_spin = self.episode_panel.jump_spin
        self.episode_jump_btn = self.episode_panel.jump_btn
        self.episode_panel.hide()

        # ---------------- 字幕 / 倍速弹出菜单 ----------------
        self.sub_menu = HudMenu(viewport, width=230)
        self.sub_menu.chosen.connect(self._on_subtitle_menu_chosen)
        self.sub_menu.hide()

        self.speed_menu = HudMenu(viewport, width=98)
        self.speed_menu.chosen.connect(self._on_speed_menu_chosen)
        self.speed_menu.hide()

        self.chapter_menu = HudMenu(viewport, width=260)
        self.chapter_menu.chosen.connect(self._on_chapter_menu_chosen)
        self.chapter_menu.hide()

        self.sr_menu = HudMenu(viewport, width=118)
        self.sr_menu.chosen.connect(self._on_sr_menu_chosen)
        self.sr_menu.hide()

        self.fg_menu = HudMenu(viewport, width=250)
        self.fg_menu.chosen.connect(self._on_fg_menu_chosen)
        self.fg_menu.hide()

        # ---------------- 鼠标活动监测（自动隐藏 HUD） ----------------
        watch: list[QWidget] = [
            self.video.viewport(),
            self.top_hud,
            self.bottom_hud,
            self.center_play_btn,
            *self.top_hud.findChildren(QWidget),
            *self.bottom_hud.findChildren(QWidget),
        ]
        for widget in watch:
            widget.setMouseTracking(True)
            widget.installEventFilter(self)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            f"""
QGraphicsView#videoCanvas {{
    background: #000000;
    border: 1px solid {theme.PLAYER_STAGE_LINE};
    border-radius: 0px;
}}
QGraphicsView#videoCanvas[fullscreen="true"] {{
    border: none;
    border-radius: 0px;
}}
QLabel#playerHudTitle {{
    color: {HUD_TEXT};
    font-size: 16px;
    font-weight: 600;
    background: transparent;
}}
QLabel#playerHudMeta {{
    color: {HUD_TEXT_DIM};
    font-size: 11.5px;
    background: transparent;
}}
QLabel#playerHudSub {{
    color: rgba(243, 248, 252, 0.86);
    font-size: 11px;
    background: transparent;
}}
QLabel#playerHudTime {{
    color: #EEF5FB;
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 12px;
    font-weight: 500;
    background: transparent;
    padding: 0 4px;
}}
QPushButton#playerCenterPlay {{
    background: transparent;
    border: none;
    padding: 0;
    min-width: 64px;
    max-width: 64px;
    min-height: 64px;
    max-height: 64px;
}}
QPushButton#playerHudBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0;
    color: {HUD_TEXT};
    min-width: 30px;
    max-width: 30px;
    min-height: 30px;
    max-height: 30px;
}}
QPushButton#playerHudBtn:hover {{
    background: rgba(255, 255, 255, 0.16);
}}
QPushButton#playerHudBtn:pressed {{
    background: rgba(255, 255, 255, 0.26);
}}
QPushButton#playerHudBtn:disabled {{
    background: transparent;
}}
QPushButton#playerHudTextBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0 7px;
    color: rgba(243, 248, 252, 0.90);
    font-size: 12px;
    font-weight: 500;
    min-height: 30px;
    max-height: 30px;
}}
QPushButton#playerHudTextBtn:hover {{
    background: rgba(255, 255, 255, 0.16);
    color: #FFFFFF;
}}
QPushButton#playerHudTextBtn:pressed {{
    background: rgba(255, 255, 255, 0.26);
}}
QPushButton#playerHudTextBtn[active="true"] {{
    color: {HUD_ACCENT_SOFT};
}}
QPushButton#playerHudTextBtn:disabled {{
    color: rgba(243, 248, 252, 0.34);
}}
QSlider#playerVolume {{
    background: transparent;
}}
QSlider#playerVolume::groove:horizontal {{
    height: 3px;
    background: rgba(255, 255, 255, 0.28);
    border-radius: 2px;
}}
QSlider#playerVolume::sub-page:horizontal {{
    background: #F3F8FC;
    border-radius: 2px;
}}
QSlider#playerVolume::add-page:horizontal {{
    background: rgba(255, 255, 255, 0.22);
    border-radius: 2px;
}}
QSlider#playerVolume::handle:horizontal {{
    width: 9px;
    height: 9px;
    margin: -4px 0;
    border-radius: 5px;
    background: #FFFFFF;
    border: none;
}}
QSlider#playerVolume::handle:horizontal:hover {{
    background: {HUD_ACCENT_SOFT};
}}
QSlider#playerVolume::sub-page:horizontal:disabled {{
    background: rgba(255, 255, 255, 0.35);
}}
QSlider#playerVolume::handle:horizontal:disabled {{
    background: rgba(255, 255, 255, 0.40);
}}
QFrame#playerPopup {{
    background: rgba(14, 20, 28, 0.94);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 10px;
}}
QLabel#playerPanelTitle {{
    color: {HUD_TEXT};
    font-size: 13px;
    font-weight: 600;
    background: transparent;
}}
QLabel#playerPanelCount {{
    color: rgba(243, 248, 252, 0.62);
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 11px;
    background: transparent;
}}
QPushButton#playerCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 5px;
    padding: 0;
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
}}
QPushButton#playerCloseBtn:hover {{
    background: rgba(255, 255, 255, 0.14);
}}
QWidget#playerEpisodeWrap {{
    background: transparent;
}}
QScrollArea#playerEpisodeScroll {{
    background: transparent;
    border: none;
}}
QScrollArea#playerEpisodeScroll > QWidget > QWidget {{
    background: transparent;
}}
QScrollArea#playerEpisodeScroll QScrollBar:vertical {{
    width: 6px;
    background: transparent;
    margin: 0;
}}
QScrollArea#playerEpisodeScroll QScrollBar::handle:vertical {{
    background: rgba(255, 255, 255, 0.28);
    border-radius: 3px;
    min-height: 24px;
}}
QScrollArea#playerEpisodeScroll QScrollBar::add-line:vertical,
QScrollArea#playerEpisodeScroll QScrollBar::sub-line:vertical {{
    height: 0;
    background: transparent;
}}
QScrollArea#playerEpisodeScroll QScrollBar::add-page:vertical,
QScrollArea#playerEpisodeScroll QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QPushButton#playerEpisodeItem {{
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid transparent;
    border-radius: 6px;
    color: rgba(243, 248, 252, 0.84);
    padding: 0 8px;
    font-size: 12px;
    min-height: 30px;
    max-height: 30px;
}}
QPushButton#playerEpisodeItem:hover {{
    background: rgba(255, 255, 255, 0.14);
    color: #FFFFFF;
}}
QPushButton#playerEpisodeItem:checked {{
    background: rgba(70, 211, 182, 0.20);
    border: 1px solid {HUD_ACCENT};
    color: {HUD_ACCENT_SOFT};
    font-weight: 600;
}}
QPushButton#playerEpisodeItem:disabled {{
    color: rgba(243, 248, 252, 0.34);
}}
QLabel#playerFooterCaption {{
    color: rgba(243, 248, 252, 0.64);
    font-size: 11.5px;
    background: transparent;
}}
QSpinBox#playerJumpSpin {{
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 5px;
    color: {HUD_TEXT};
    padding: 0 4px;
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 12px;
    min-width: 56px;
    max-width: 56px;
    min-height: 28px;
    max-height: 28px;
}}
QSpinBox#playerJumpSpin:focus {{
    border-color: {HUD_ACCENT};
}}
QPushButton#playerJumpBtn {{
    background: {HUD_ACCENT};
    border: none;
    border-radius: 5px;
    color: {HUD_ACCENT_INK};
    font-size: 11.5px;
    font-weight: 700;
    padding: 0 10px;
    min-width: 52px;
    max-width: 52px;
    min-height: 28px;
    max-height: 28px;
}}
QPushButton#playerJumpBtn:hover {{
    background: #5ADFC3;
}}
QPushButton#playerJumpBtn:pressed {{
    background: #37BFA4;
}}
QPushButton#playerJumpBtn:disabled {{
    background: rgba(255, 255, 255, 0.10);
    color: rgba(243, 248, 252, 0.36);
}}
QPushButton#playerMenuItem {{
    background: transparent;
    border: none;
    border-radius: 5px;
    color: rgba(243, 248, 252, 0.88);
    font-size: 12px;
    padding: 0 8px;
    min-height: 30px;
    max-height: 30px;
}}
QPushButton#playerMenuItem:hover {{
    background: rgba(255, 255, 255, 0.13);
    color: #FFFFFF;
}}
QPushButton#playerMenuItem[current="true"] {{
    color: {HUD_ACCENT_SOFT};
    font-weight: 600;
}}
QLabel#playerMenuHint {{
    color: rgba(243, 248, 252, 0.52);
    font-size: 11.5px;
    background: transparent;
    padding: 4px 8px;
}}
"""
        )

    # ------------------------------------------------------------------ 主题 / 图标

    def _set_controls_enabled(self, enabled: bool) -> None:
        for widget in (
            self.play_btn,
            self.prev_ep_btn,
            self.next_ep_btn,
            self.seek_slider,
            self.speed_btn,
            self.subtitle_btn,
            self.sr_btn,
            self.bookmark_btn,
            self.episode_btn,
            self.chapter_btn,
            self.mute_btn,
            self.volume_slider,
            self.fullscreen_btn,
        ):
            widget.setEnabled(enabled)

    def _sync_icons(self) -> None:
        text = QColor(HUD_TEXT)
        playing = self._play_state == "playing"
        self.play_btn.setIcon(_player_icon("pause" if playing else "play", text, 19))
        self.play_btn.setIconSize(QSize(19, 19))
        self.prev_ep_btn.setIcon(_player_icon("prev", text, 15))
        self.next_ep_btn.setIcon(_player_icon("next", text, 15))
        self.mute_btn.setIcon(
            _player_icon("mute" if self.mute_btn.isChecked() else "volume", text, 16)
        )
        self.fullscreen_btn.setIcon(
            _player_icon(
                "fullscreen_exit" if self._fullscreen_ui else "fullscreen", text, 16
            )
        )
        self.episode_btn.setIcon(_player_icon("list", text, 14))
        self.chapter_btn.setIcon(_player_icon("chapter", text, 13))
        self.bookmark_btn.setIcon(_player_icon("bookmark", text, 13))

    def _repolish(self, widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _subtitle_total(self) -> int:
        return len(self._sub_paths) + len(self._embedded_tracks)

    def _subtitle_label_at(self, choice: int) -> str:
        if choice <= 0:
            return ""
        external = len(self._sub_paths)
        if choice <= external:
            return self._sub_paths[choice - 1].name
        index = choice - external - 1
        if 0 <= index < len(self._embedded_tracks):
            return self._embedded_tracks[index].display_name
        return ""

    def _sync_subtitle_btn(self) -> None:
        active = self._track is not None
        self.subtitle_btn.setProperty("active", active)
        self._repolish(self.subtitle_btn)
        total = self._subtitle_total()
        if active and 0 < self._sub_choice <= total:
            name = self._subtitle_label_at(self._sub_choice)
            self.subtitle_btn.setToolTip(f"当前字幕：{name}（点击切换 / 关闭）")
        elif total:
            self.subtitle_btn.setToolTip("字幕已关闭（点击重新选择）")
        elif self._embedded_errors:
            self.subtitle_btn.setToolTip(
                f"内嵌字幕暂不支持显示：{self._embedded_errors[0].error}"
            )
        else:
            self.subtitle_btn.setToolTip("未找到同名字幕（.ass / .ssa / .srt / .vtt / .sup）")

    def _sync_fullscreen_button(self) -> None:
        self.fullscreen_btn.setToolTip(
            "退出全屏（F / Esc / F11 / 双击画面）"
            if self._fullscreen_ui
            else "全屏播放（F / F11 / 双击画面）"
        )
        self._sync_icons()

    def _set_sub_status(self, text: str, tone: str = "muted") -> None:
        self._sub_status_text = text
        self._sub_status_tone = tone if tone in HUD_STATUS_COLORS else "muted"
        self.sub_status.setToolTip(text)
        self._paint_sub_status()

    def _paint_sub_status(self) -> None:
        color = HUD_STATUS_COLORS.get(self._sub_status_tone, HUD_STATUS_COLORS["muted"])
        escaped = html.escape(self._sub_status_text)
        self.sub_status.setText(
            f"<span style='color:{color}'>●</span>&nbsp;{escaped}"
        )

    def refresh_theme(self) -> None:
        self._apply_style()
        self.video.refresh_theme()
        self._paint_sub_status()
        self._sync_icons()
        self._repolish(self.video)
        for widget in (self.top_hud, self.bottom_hud, self.episode_panel):
            self._repolish(widget)

    def _speed_rate(self) -> float:
        return self._speed

    def _speed_label(self) -> str:
        for label, rate in SPEEDS:
            if abs(rate - self._speed) < 1e-6:
                return label
        return f"{self._speed:g}x"

    # ------------------------------------------------------------------ 加载界面

    def is_loading(self) -> bool:
        """当前是否正在显示加载界面。"""
        return bool(self._loading)

    def _begin_loading(self) -> None:
        """显示灰色加载界面并开始点状环形动效（重复调用不会重置动画）。"""
        if self._closed:
            return
        self._loading = True
        self.video.show_loading()
        self._raise_hud()
        self._loading_guard.start()

    def _finish_loading(self) -> None:
        """收起加载界面，露出视频画面 / 超分输出，并恢复正常信息栏。"""
        if not self._loading:
            return
        self._loading = False
        self._loading_guard.stop()
        self.video.hide_loading()
        if self._video_path is not None and not self._closed:
            self._update_info()

    def _normal_media_buffered(self) -> bool:
        if self.player is None or QMediaPlayer is None:
            return False
        try:
            status = self.player.mediaStatus()
        except Exception:  # noqa: BLE001 - 后端异常时靠媒体状态信号兜底
            return False
        return status in (
            QMediaPlayer.MediaStatus.BufferedMedia,
            QMediaPlayer.MediaStatus.EndOfMedia,
        )

    def _maybe_finish_normal_loading(self) -> None:
        """普通输出（未开超分 / 补帧）在媒体缓冲就绪且已开始播放后收起加载界面。"""
        if not self._loading or self._sr_active or self._closed:
            return
        if self._play_state != "playing":
            return
        if self._normal_media_buffered():
            self._finish_loading()

    # ------------------------------------------------------------------ 播放状态

    def _refresh_play_button(self) -> None:
        playing = self._play_state == "playing"
        self.play_btn.setToolTip("暂停（空格）" if playing else "播放 / 继续播放（空格）")
        self._sync_icons()

    def _set_play_state(self, state: str) -> None:
        state = str(state or "idle")
        if state == self._play_state:
            return
        self._play_state = state
        self._refresh_play_button()
        self._sync_center_play()
        if state == "playing":
            self._restart_hud_timer()
        else:
            self._hud_timer.stop()
            if self._video_path is not None:
                self._set_hud_visible(True)
        self._sync_chapter_controls()
        self.playback_state_changed.emit(state)

    def _sync_center_play(self) -> None:
        show = (
            self._video_path is not None
            and self._hud_visible
            and self._play_state in ("paused", "stopped", "ended")
        )
        self.center_play_btn.setVisible(show)
        if show:
            self._layout_hud()

    # ------------------------------------------------------------------ 悬浮控件显隐

    def _popup_open(self) -> bool:
        return bool(self._popup_kind)

    def _restart_hud_timer(self) -> None:
        if self._play_state == "playing" and not self._popup_open():
            self._hud_timer.start(HUD_HIDE_MS)
        else:
            self._hud_timer.stop()

    def _on_user_activity(self) -> None:
        if self._video_path is None:
            return
        if not self._hud_visible:
            self._set_hud_visible(True)
        self._restart_hud_timer()

    def _maybe_hide_hud(self) -> None:
        if self._play_state != "playing" or self._popup_open():
            return
        if self.bottom_hud.underMouse() or self.top_hud.underMouse():
            self._restart_hud_timer()
            return
        self._set_hud_visible(False)

    def _set_hud_visible(self, visible: bool, *, force: bool = False) -> None:
        visible = bool(visible)
        if not force and visible == self._hud_visible:
            return
        self._hud_visible = visible
        show = visible and self._video_path is not None
        self.top_hud.setVisible(show)
        self.bottom_hud.setVisible(show)
        if not show:
            self.center_play_btn.hide()
            self._hide_bookmark_tip()
        else:
            self._sync_center_play()
        self.video.overlay.set_bottom_reserve(58.0 if show else 0.0)
        cursor = (
            Qt.CursorShape.BlankCursor
            if (self._video_path is not None and not visible)
            else Qt.CursorShape.ArrowCursor
        )
        self.video.viewport().setCursor(cursor)
        if show:
            self._layout_hud()

    def _raise_hud(self) -> None:
        # 层级：超分画面（最底）→ 加载界面 → 字幕覆盖层 → HUD / 弹层（最顶）
        if self.video.sr_surface is not None:
            self.video.sr_surface.lower()
        if self.video.is_loading():
            self.video.loading_overlay.raise_()
        self.video.overlay.raise_()
        for widget in (
            self.top_hud,
            self.bottom_hud,
            self.center_play_btn,
            self.episode_panel,
            self.chapter_menu,
            self.sub_menu,
            self.speed_menu,
            self.sr_menu,
            self.fg_menu,
            self.bookmark_tip,
        ):
            widget.raise_()

    # ------------------------------------------------------------------ 画面与悬浮控件布局

    def _video_aspect(self) -> float:
        """当前视频宽高比；还没拿到原生尺寸时先按 16:9。"""
        width, height = self._video_size
        if width > 0 and height > 0:
            return width / height
        return 16.0 / 9.0

    def _layout_video(self) -> None:
        """窗口模式下让画布贴合视频宽高比（居中，四周留页面底色，不出现黑边）。

        过去画布铺满整个高工作区，16:9 视频只按宽度缩放，上下会留出大块黑边；
        现在画布尺寸跟着视频比例走，画面恰好铺满画布，控件也真正浮在画面上。
        全屏时画布铺满屏幕，仅在屏幕与视频比例不同时由播放器等比居中。
        """
        margins = self._root_layout.contentsMargins()
        avail_w = int(self.width() - margins.left() - margins.right())
        avail_h = int(self.height() - margins.top() - margins.bottom())
        if avail_w <= 0 or avail_h <= 0:
            return
        if self._fullscreen_ui:
            width, height = avail_w, avail_h
        else:
            aspect = self._video_aspect()
            width = avail_w
            height = int(round(width / aspect))
            if height > avail_h:
                height = avail_h
                width = int(round(height * aspect))
            width = max(160, min(avail_w, width))
            height = max(90, min(avail_h, height))
        self.video.set_fill_canvas(not self._fullscreen_ui)
        if self.video.width() != width or self.video.height() != height:
            self.video.setFixedSize(width, height)
            self._root_layout.activate()
            self._layout_hud()
        elif self.video.x() != (self.width() - width) // 2:
            self._root_layout.activate()

    def _layout_hud(self) -> None:
        viewport = self.video.viewport()
        width, height = viewport.width(), viewport.height()
        if width <= 0 or height <= 0:
            return
        self._hide_bookmark_tip()
        if self.video.overlay.geometry() != viewport.rect():
            self.video.overlay.setGeometry(viewport.rect())
        if self.video.loading_overlay.geometry() != viewport.rect():
            self.video.loading_overlay.setGeometry(viewport.rect())
        top_h = TOP_HUD_H_FULL if self._fullscreen_ui else TOP_HUD_H
        bottom_h = BOTTOM_HUD_H_FULL if self._fullscreen_ui else BOTTOM_HUD_H
        self.top_hud.setGeometry(0, 0, width, top_h)
        self.bottom_hud.setGeometry(0, height - bottom_h, width, bottom_h)
        if self._fullscreen_ui:
            self.top_hud.layout().setContentsMargins(32, 14, 32, 10)
            self._bottom_layout.setContentsMargins(32, 20, 32, 18)
        else:
            self.top_hud.layout().setContentsMargins(16, 12, 16, 8)
            self._bottom_layout.setContentsMargins(16, 16, 16, 12)

        button_w = self.center_play_btn.width()
        button_h = self.center_play_btn.height()
        self.center_play_btn.move(
            (width - button_w) // 2, (height - button_h) // 2
        )
        self._layout_popups()
        self._raise_hud()

    def _layout_popups(self) -> None:
        if not self._popup_kind:
            return
        viewport = self.video.viewport()
        width = viewport.width()
        top_limit = 12
        side = 24 if self._fullscreen_ui else 16
        anchor_bottom = self.bottom_hud.y() - 10
        if self._popup_kind == "episode":
            panel = self.episode_panel
            panel_w = min(EPISODE_PANEL_W, max(240, width - 2 * side))
            avail = max(140, anchor_bottom - top_limit)
            max_scroll = max(56, avail - EPISODE_PANEL_CHROME_H)
            scroll_h = max(36, min(panel.ideal_scroll_height(), max_scroll))
            panel.apply_geometry(panel_w, scroll_h)
            panel_h = panel.height()
            x = width - panel_w - side
            y = max(top_limit, anchor_bottom - panel_h)
            panel.move(x, y)
            panel.ensure_current_visible()
            return
        if self._popup_kind == "subtitle":
            menu, anchor = self.sub_menu, self.subtitle_btn
        elif self._popup_kind == "speed":
            menu, anchor = self.speed_menu, self.speed_btn
        elif self._popup_kind == "chapter":
            menu, anchor = self.chapter_menu, self.chapter_btn
        else:
            menu, anchor = self.sr_menu, self.sr_btn
        menu.adjustSize()
        menu_w, menu_h = menu.width(), menu.height()
        base = anchor.mapTo(viewport, QPoint(anchor.width(), 0))
        x = base.x() - menu_w
        x = max(8, min(width - menu_w - 8, x))
        y = max(top_limit, anchor_bottom - menu_h)
        menu.move(x, y)

    # ------------------------------------------------------------------ 弹出层

    def _close_popups(self) -> None:
        had = bool(self._popup_kind)
        self._popup_kind = ""
        self.episode_panel.hide()
        self.chapter_menu.hide()
        self.sub_menu.hide()
        self.speed_menu.hide()
        self.sr_menu.hide()
        self.fg_menu.hide()
        if had:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            self._restart_hud_timer()

    def _prepare_popup(self, kind: str) -> None:
        self._hud_timer.stop()
        self._set_hud_visible(True)

    def _toggle_episode_panel(self) -> None:
        if self._popup_kind == "episode":
            self._close_popups()
            return
        self._close_popups()
        self._popup_kind = "episode"
        self._prepare_popup("episode")
        self._sync_episode_ui()
        self.episode_panel.show()
        self._layout_hud()
        self.episode_panel.raise_()
        self.episode_panel.ensure_current_visible()

    def _toggle_subtitle_menu(self) -> None:
        if self._popup_kind == "subtitle":
            self._close_popups()
            return
        self._close_popups()
        self._popup_kind = "subtitle"
        self._prepare_popup("subtitle")
        labels = (
            ["关闭字幕"]
            + [sub.name for sub in self._sub_paths]
            + [track.display_name for track in self._embedded_tracks]
        )
        total = self._subtitle_total()
        current = self._sub_choice if total else 0
        if total:
            hint = ""
        elif self._embedded_errors:
            hint = f"内嵌字幕暂不支持显示：{self._embedded_errors[0].error}"
        else:
            hint = "未找到同名字幕（.ass / .ssa / .srt / .vtt / .sup）"
        self.sub_menu.set_items(labels, current, hint=hint)
        self.sub_menu.show()
        self._layout_hud()
        self.sub_menu.raise_()

    def _toggle_speed_menu(self) -> None:
        if self._popup_kind == "speed":
            self._close_popups()
            return
        self._close_popups()
        self._popup_kind = "speed"
        self._prepare_popup("speed")
        labels = [label for label, _rate in SPEEDS]
        current = next(
            (i for i, (_label, rate) in enumerate(SPEEDS) if abs(rate - self._speed) < 1e-6),
            -1,
        )
        self.speed_menu.set_items(labels, current)
        self.speed_menu.show()
        self._layout_hud()
        self.speed_menu.raise_()

    def _on_subtitle_menu_chosen(self, index: int) -> None:
        self.select_subtitle(index)
        self._close_popups()

    def _on_speed_menu_chosen(self, index: int) -> None:
        if 0 <= index < len(SPEEDS):
            self.set_speed(SPEEDS[index][1])
        self._close_popups()

    # ------------------------------------------------------------------ 内置章节

    def _chapter_items(self) -> list[dict]:
        items: list[dict] = []
        for index, chapter in enumerate(self._chapters):
            items.append(
                {
                    "position_ms": int(chapter.start_ms),
                    "title": chapter.title or f"章节 {index + 1}",
                    "clock_text": chapter.clock(),
                    "level": int(chapter.level),
                }
            )
        return items

    def _sync_chapter_controls(self) -> None:
        button = getattr(self, "chapter_btn", None)
        if button is None:
            return
        count = len(self._chapters)
        ready = self._play_state in ("playing", "paused", "stopped", "ended")
        button.setEnabled(self._available and count > 0 and ready)
        if count:
            button.setToolTip(f"内置章节：共 {count} 章，点击展开章节菜单跳转")
        elif self._video_path is not None:
            button.setToolTip("当前视频没有内置章节")
        else:
            button.setToolTip("内置章节（打开带章节的 MKV 后可用）")

    def _sync_chapters_ui(self) -> None:
        self.seek_slider.set_chapters(self._chapter_items())
        self._sync_chapter_controls()
        if self._popup_kind == "chapter":
            if self._chapters:
                self._layout_popups()
            else:
                self._close_popups()

    def _load_chapters(self, path: Path) -> None:
        """读取当前视频的内置章节（仅 MKV / WebM），失败时按无章节处理。"""
        chapters: list[mkv_mod.Chapter] = []
        if path.suffix.lower() in (".mkv", ".webm"):
            try:
                chapters = mkv_mod.read_chapters(path)
            except Exception:  # noqa: BLE001 - 章节读失败不能影响播放
                chapters = []
        self._chapters = chapters
        self._sync_chapters_ui()
        if chapters:
            self.console.write(f"已读取内置章节：共 {len(chapters)} 章", "info")

    def chapter_index_at(self, position_ms: int) -> int:
        """当前播放位置所属章节的序号（章节按起点升序）；没有则返回 -1。"""
        if not self._chapters:
            return -1
        pos = int(position_ms)
        found = -1
        for index, chapter in enumerate(self._chapters):
            if chapter.start_ms <= pos:
                found = index
            else:
                break
        return found

    def jump_to_chapter(self, index: int) -> bool:
        """跳到第 index 个内置章节（从 0 开始，顺序与章节菜单一致）。"""
        if not 0 <= index < len(self._chapters):
            return False
        if not self._available or self.player is None or self._video_path is None:
            return False
        if self._play_state in ("loading", "idle", "error"):
            return False
        chapter = self._chapters[index]
        self._seek_to(chapter.start_ms)
        name = chapter.title or f"章节 {index + 1}"
        self.console.write(f"跳到章节：{chapter.clock()} {name}", "info")
        self._on_user_activity()
        return True

    def _toggle_chapter_menu(self) -> None:
        if self._popup_kind == "chapter":
            self._close_popups()
            return
        if not self._chapters or not self._available or self.player is None:
            return
        self._close_popups()
        self._popup_kind = "chapter"
        self._prepare_popup("chapter")
        items = self._chapter_items()
        labels = [
            f"{item['clock_text']}  {'  ' * int(item['level'])}{item['title']}"
            for item in items
        ]
        current = self.chapter_index_at(self.current_position_ms())
        self.chapter_menu.set_items(labels, current)
        self.chapter_menu.show()
        self._layout_hud()
        self.chapter_menu.raise_()

    def _on_chapter_menu_chosen(self, index: int) -> None:
        self._close_popups()
        self.jump_to_chapter(index)

    def _on_chapter_hovered(self, chapter, x_local: float) -> None:
        """悬浮到进度条章节刻度上：显示章节名与起点时间。"""
        if chapter is None or not self._hud_visible:
            self._hide_bookmark_tip()
            return
        self.bookmark_tip.set_chapter(chapter)
        self._place_bookmark_tip(float(x_local))

    # ------------------------------------------------------------------ 超分辨率

    def _toggle_sr_menu(self) -> None:
        if self._popup_kind == "sr":
            self._close_popups()
            return
        self._close_popups()
        self._popup_kind = "sr"
        self._prepare_popup("sr")
        labels = [label for _mode, label in superres.MODES]
        current = superres.mode_index(self._sr_mode)
        hint = ""
        if self._video_sink is None or self.video.sr_surface is None:
            hint = "当前环境不支持超分辨率"
        elif self.video.sr_surface is not None and not self.video.sr_surface.is_gl_backend():
            hint = "当前使用 CPU 高质量缩放"
        self.sr_menu.set_items(labels, current, hint=hint)
        self.sr_menu.show()
        self._layout_hud()
        self.sr_menu.raise_()

    def _on_sr_menu_chosen(self, index: int) -> None:
        if 0 <= index < len(superres.MODES):
            self.set_super_resolution(superres.MODES[index][0])
        self._close_popups()

    def _sync_sr_btn(self) -> None:
        label = superres.mode_label(self._sr_mode)
        enabled = bool(self._sr_active)
        supported = self._video_sink is not None and self.video.sr_surface is not None
        self.sr_btn.setText("超分" if not enabled else f"超分·{label}")
        self.sr_btn.setProperty("active", enabled)
        self._repolish(self.sr_btn)
        if not supported:
            self.sr_btn.setToolTip("当前环境不支持超分辨率")
        elif enabled:
            backend = (
                self.video.sr_surface.backend_name()
                if self.video.sr_surface is not None
                else ""
            )
            self.sr_btn.setToolTip(
                f"超分辨率：{label}（{backend}；点击切换 禁用 / 效率 / 画质）"
            )
        else:
            self.sr_btn.setToolTip("超分辨率：禁用（点击切换 禁用 / 效率 / 画质）")

    def _apply_sr_pipeline(self) -> bool:
        """统一特效输出管线：超分 / 补帧任一开启就切到 QVideoSink 输出层。

        两者共用同一块 ``SuperResolutionSurface``：解码帧先按帧节奏配成 (A, B)，
        在源分辨率合成中间帧，之后可继续走超分链或直接呈现；都关闭时回到
        ``QGraphicsVideoItem`` 的原生画面。
        """
        supported = (
            self.player is not None
            and self._video_sink is not None
            and self.video.sr_surface is not None
        )
        sr_want = supported and self._sr_mode != superres.MODE_OFF
        fg_want = supported and framegen.is_enabled(self._fg_mode)
        want = bool(sr_want or fg_want)
        if self.player is not None:
            try:
                if want and not self._use_sink:
                    self.video.sr_surface.clear()
                    self._sr_last_size = (0, 0)
                    self.player.setVideoSink(self._video_sink)
                    self._use_sink = True
                elif not want and self._use_sink:
                    if self.video.video_item is not None:
                        self.player.setVideoOutput(self.video.video_item)
                    self._use_sink = False
            except Exception as exc:  # noqa: BLE001 - 切输出失败时退回普通画面
                want = False
                self._use_sink = False
                self.console.write(f"特效输出切换失败：{exc}，已恢复普通播放", "warn")
        self._sr_active = bool(want)
        self._fg_active = bool(fg_want and want)
        self.video.set_sr_mode(self._sr_mode)
        self.video.set_sr_active(self._sr_active)
        if self.video.sr_surface is not None:
            self.video.sr_surface.set_interp_mode(
                self._fg_mode if self._fg_active else framegen.MODE_OFF
            )
        if not self._fg_active:
            self._reset_fg_pair()
        self._update_fg_timer()
        self._sync_sr_btn()
        self._sync_fg_btn()
        self._update_info()
        self._maybe_finish_normal_loading()
        return self._sr_active

    def set_super_resolution(self, mode, *, persist: bool = True) -> None:
        """切换超分辨率模式（禁用 / 效率 / 画质）；默认写入配置供下次启动沿用。"""
        new_mode = superres.normalize_mode(mode)
        changed = new_mode != self._sr_mode
        self._sr_mode = new_mode
        if hasattr(self, "cfg") and self.cfg is not None:
            self.cfg.player_super_resolution = new_mode
            if persist and changed:
                try:
                    self.cfg.save()
                except OSError as exc:
                    self.console.write(f"超分辨率设置保存失败：{exc}", "warn")
        active = self._apply_sr_pipeline()
        if changed or not active:
            if active:
                backend = (
                    self.video.sr_surface.backend_name()
                    if self.video.sr_surface is not None
                    else ""
                )
                self.console.write(
                    f"{superres.describe(new_mode)} · 渲染：{backend}", "info"
                )
            else:
                self.console.write(superres.describe(new_mode), "info")

    def apply_config(self) -> None:
        """设置页保存后同步特效模式（不重复写配置）。"""
        if self.cfg is None:
            return
        mode = superres.normalize_mode(
            getattr(self.cfg, "player_super_resolution", superres.DEFAULT_MODE)
        )
        self.set_super_resolution(mode, persist=False)
        self.set_frame_gen(
            framegen.normalize_mode(
                getattr(self.cfg, "player_frame_gen", framegen.DEFAULT_MODE)
            ),
            persist=False,
        )
        self.set_frame_gen_fps(
            framegen.normalize_fps(
                getattr(self.cfg, "player_frame_gen_fps", framegen.DEFAULT_FPS)
            ),
            persist=False,
        )
        self.seek_slider.set_seek_step_ms(self._seek_step_ms())

    def _on_sr_notice(self, message: str) -> None:
        self.console.write(message, "warn")
        if (
            self._fg_mode == framegen.MODE_FLOW
            and self.video.sr_surface is not None
            and not self.video.sr_surface.is_gl_backend()
        ):
            self.console.write("实时补帧已降级为两帧叠加：光流需要 OpenGL 3.3", "warn")
        self._sync_sr_btn()
        self._sync_fg_btn()

    # ------------------------------------------------------------------ 实时补帧

    def _fg_hint(self) -> str:
        """按钮提示 / 菜单提示：模式说明 + 实时管道指标。"""
        text = framegen.describe(self._fg_mode, self._fg_fps)
        if not framegen.is_enabled(self._fg_mode):
            return f"{text}\n配对等待：需要等下一帧到来才能合成中间帧，画面比声音晚约一个源帧间隔。"
        if self._video_sink is None or self.video.sr_surface is None:
            return f"{text}\n当前环境不支持（缺少 QVideoSink 输出层）。"
        if not self.video.sr_surface.is_gl_backend():
            return f"{text}\n当前为 CPU 回退：仅混合模式可用半透明叠加，光流需要 OpenGL。"
        stats = self._fg_pacer.snapshot()
        if stats.passthrough:
            state = "源帧率已达到目标，直通显示（不插帧）"
        else:
            state = (
                f"输入 {stats.input_fps:.0f} → 输出 {stats.output_fps:.0f} fps"
                f" · 已合成 {stats.synthesized} 帧 · 晚到配对 {stats.late_pairs}"
            )
        return (
            f"{text}\n{state}\n"
            f"缓冲 {stats.buffered} 帧 · 配对等待约 {stats.latency_ms:.0f} ms"
            "（以音频为主时钟，不累积延迟）"
        )

    def _toggle_fg_menu(self) -> None:
        if self._popup_kind == "fg":
            self._close_popups()
            return
        self._close_popups()
        self._popup_kind = "fg"
        self._prepare_popup("fg")
        labels = [label for _mode, label in framegen.MODES]
        labels += [f"目标 {framegen.fps_label(fps)}" for fps in framegen.FPS_OPTIONS]
        self.fg_menu.set_items(
            labels, framegen.mode_index(self._fg_mode), hint=self._fg_hint()
        )
        self.fg_menu.show()
        self._layout_hud()
        self.fg_menu.raise_()

    def _on_fg_menu_chosen(self, index: int) -> None:
        modes = len(framegen.MODES)
        if 0 <= index < modes:
            self.set_frame_gen(framegen.MODES[index][0])
        elif modes <= index < modes + len(framegen.FPS_OPTIONS):
            self.set_frame_gen_fps(framegen.FPS_OPTIONS[index - modes])
        self._close_popups()

    def _sync_fg_btn(self) -> None:
        label = framegen.mode_label(self._fg_mode)
        enabled = bool(self._fg_active)
        self.fg_btn.setText("补帧" if not enabled else f"补帧·{label}")
        self.fg_btn.setProperty("active", enabled)
        self._repolish(self.fg_btn)
        self.fg_btn.setToolTip(self._fg_hint())

    def set_frame_gen(self, mode, *, persist: bool = True) -> None:
        """切换补帧模式（禁用 / 混合 / 光流）；默认写入配置供下次启动沿用。"""
        new_mode = framegen.normalize_mode(mode)
        changed = new_mode != self._fg_mode
        self._fg_mode = new_mode
        if hasattr(self, "cfg") and self.cfg is not None:
            self.cfg.player_frame_gen = new_mode
            if persist and changed:
                try:
                    self.cfg.save()
                except OSError as exc:
                    self.console.write(f"补帧设置保存失败：{exc}", "warn")
        self._apply_sr_pipeline()
        if changed:
            self.console.write(framegen.describe(new_mode, self._fg_fps), "info")

    def set_frame_gen_fps(self, fps, *, persist: bool = True) -> None:
        """切换目标输出帧率（60 / 90 / 120）；显示节奏与定时器间隔同步收敛。"""
        value = framegen.normalize_fps(fps)
        changed = value != self._fg_fps
        self._fg_fps = value
        self._fg_pacer.set_target_fps(value)
        self._update_fg_timer()
        if hasattr(self, "cfg") and self.cfg is not None:
            self.cfg.player_frame_gen_fps = value
            if persist and changed:
                try:
                    self.cfg.save()
                except OSError as exc:
                    self.console.write(f"补帧设置保存失败：{exc}", "warn")
        self._sync_fg_btn()
        self._update_info()
        if changed:
            self.console.write(f"补帧目标帧率：{framegen.fps_label(value)}", "info")

    def _update_fg_timer(self) -> None:
        playing = (
            self.player is not None
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )
        if self._fg_active and playing and not self._closed:
            self._fg_timer.setInterval(max(1, int(round(1000.0 / max(1, self._fg_fps)))))
            if not self._fg_timer.isActive():
                self._fg_timer.start()
        else:
            self._fg_timer.stop()

    def _reset_fg_pair(self) -> None:
        """切集 / 跳转 / 暂停恢复 / 关闭补帧：丢弃旧配对与节奏统计。"""
        self._fg_pacer.reset()
        self._fg_prev_image = None
        self._fg_cur_image = None
        self._fg_pair_active = False
        surface = getattr(getattr(self, "video", None), "sr_surface", None)
        if surface is not None:
            surface.clear_pair()

    def _on_fg_tick(self) -> None:
        """显示节拍：按目标帧率轮询相位，只在需要时重绘一次插值帧。"""
        if self._closed or not self._fg_active or not self._fg_pair_active:
            return
        surface = getattr(getattr(self, "video", None), "sr_surface", None)
        if surface is None:
            return
        phase = self._fg_pacer.poll()
        if phase is not None:
            surface.set_phase(phase)

    def _on_video_frame(self, frame) -> None:
        """QVideoSink 新帧 → 帧节奏 / 特效输出层；同时维护原生尺寸与信息栏。"""
        if self._closed or not self._sr_active or self.video.sr_surface is None:
            return
        try:
            if frame is None or not frame.isValid():
                return
            image = frame.toImage()
        except Exception:  # noqa: BLE001 - 单帧转换失败直接跳过
            return
        try:  # QVideoFrame.startTime() 在部分 Qt 版本缺失：退回按估计帧间隔外推
            pts = int(frame.startTime())
        except Exception:  # noqa: BLE001
            pts = -1
        if image is None or image.isNull():
            return
        if image.format() != QImage.Format.Format_RGBA8888:
            image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        self._sr_frames_received += 1
        size = (image.width(), image.height())
        if size != self._sr_last_size:
            self._sr_last_size = size
            self.video.set_native_size(size[0], size[1])
        surface = self.video.sr_surface
        if not self._fg_active:
            surface.set_frame(image)
        else:
            result = self._fg_pacer.push_frame(pts if pts >= 0 else None)
            prev = self._fg_cur_image
            self._fg_cur_image = image
            if result.reset:
                self._fg_prev_image = None
                self._fg_pair_active = False
                surface.clear_pair()
                surface.set_frame(image)
            elif result.paired and not result.passthrough and prev is not None:
                self._fg_prev_image = prev
                self._fg_pair_active = True
                surface.set_pair(prev, image, self._fg_pacer.phase())
            else:
                self._fg_prev_image = None
                self._fg_pair_active = False
                surface.clear_pair()
                surface.set_frame(image)
        # 开启超分 / 补帧时，起播阶段要等首帧真正送到输出层后才收起加载界面
        if self._loading:
            self._finish_loading()

    def _on_video_clicked(self) -> None:
        if self._popup_open():
            self._close_popups()
            return
        self.play_pause()
        self._on_user_activity()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is self.video.viewport():
            if event.type() == QEvent.Type.Resize:
                self._layout_hud()
            elif event.type() in (
                QEvent.Type.MouseMove,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonRelease,
                QEvent.Type.Enter,
                QEvent.Type.Wheel,
            ):
                self._on_user_activity()
        elif event.type() in (
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.Enter,
            QEvent.Type.Wheel,
        ):
            self._on_user_activity()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._layout_video()
        self._layout_hud()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._layout_video()
        self._layout_hud()
        self._on_user_activity()
        # 播放标签页显示 / 切回时主动拿焦点，方向键、空格、M / F 等快捷键立即生效
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    # ------------------------------------------------------------------ 选集 / 集数跳转

    def open_playlist(
        self,
        title: str,
        episodes: list[dict],
        start_path: str | Path | None = None,
        *,
        work_id: str = "",
        meta: dict | None = None,
        start_ms: int | None = None,
    ) -> bool:
        """按作品集数列表打开播放页：支持选集、上一集 / 下一集与跳转。

        ``meta`` 是书签分组用的元信息（anime / season / season_index）；
        ``start_ms`` 给定时首集加载完成后直接跳到该时间点（书签一键跳转播放用）。
        """
        normalized: list[dict] = []
        for item in episodes or []:
            if isinstance(item, dict):
                raw = item.get("path") or item.get("rel") or ""
                label = str(item.get("label") or "").strip()
                name = str(item.get("name") or "").strip()
            else:
                raw, label, name = item, "", ""
            text = str(raw or "").strip()
            if not text:
                continue
            path = Path(text).expanduser()
            try:
                path = path.resolve()
            except OSError:
                pass
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            resume_ms = 0
            if isinstance(item, dict):
                try:
                    resume_ms = max(0, int(item.get("resume_ms") or 0))
                except (TypeError, ValueError):
                    resume_ms = 0
            normalized.append(
                {
                    "path": path,
                    "label": label or path.stem,
                    "name": name or path.name,
                    "resume_ms": resume_ms,
                }
            )
        if not normalized:
            self.console.write("播放列表里没有可播放的视频。", "warn")
            return False
        self._work_title = str(title or "").strip()
        self._work_id = str(work_id or "").strip()
        self._work_meta = dict(meta or {})
        self._episodes = normalized
        start_index = 0
        if start_path:
            target = Path(str(start_path)).expanduser()
            try:
                target = target.resolve()
            except OSError:
                pass
            key = os.path.normcase(str(target))
            for index, item in enumerate(normalized):
                if os.path.normcase(str(item["path"])) == key:
                    start_index = index
                    break
        self._close_popups()
        self._episode_index = start_index
        self._force_start_ms = (
            max(0, int(start_ms)) if start_ms is not None else None
        )
        self._rebuild_episode_ui()
        return self._load_video(Path(str(normalized[start_index]["path"])))

    def _rebuild_episode_ui(self) -> None:
        self._syncing_episode_ui = True
        try:
            self.episode_panel.set_episodes(self._episodes, self._episode_index)
            self.episode_jump_spin.setRange(1, max(1, len(self._episodes)))
        finally:
            self._syncing_episode_ui = False
        self._sync_episode_ui()

    def _sync_episode_ui(self) -> None:
        count = len(self._episodes)
        index = self._episode_index
        if not 0 <= index < count:
            index = -1
        self._syncing_episode_ui = True
        try:
            self.episode_panel.set_current(index)
            self.episode_panel.set_jump(count, index, count > 1 and self._available)
        finally:
            self._syncing_episode_ui = False
        self.episode_count_label.setText(
            f"{index + 1} / {count}" if count and index >= 0 else "0 / 0"
        )
        if count and index >= 0:
            self.episode_btn.setToolTip(f"选集：共 {count} 集（当前第 {index + 1} 项）")
        else:
            self.episode_btn.setToolTip("选集")
        self._sync_episode_controls()
        if self._popup_kind == "episode":
            self._layout_popups()

    def _sync_episode_controls(self) -> None:
        count = len(self._episodes)
        multi = count > 1 and self._available
        self.episode_btn.setEnabled(count > 0 and self._available)
        self.prev_ep_btn.setEnabled(multi and self._episode_index > 0)
        self.next_ep_btn.setEnabled(
            multi and 0 <= self._episode_index < count - 1
        )
        self.episode_jump_spin.setEnabled(multi)
        self.episode_jump_btn.setEnabled(multi)

    def _on_episode_clicked(self, index: int) -> None:
        if self._syncing_episode_ui:
            return
        if not self.jump_to_index(index):
            self._sync_episode_ui()

    def _jump_from_spin(self) -> None:
        if self._syncing_episode_ui:
            return
        self.jump_to_episode(self.episode_jump_spin.value())

    def previous_episode(self) -> bool:
        return self.jump_to_index(self._episode_index - 1)

    def next_episode(self) -> bool:
        return self.jump_to_index(self._episode_index + 1)

    def jump_to_episode(self, number: int) -> bool:
        """跳到第 number 集（从 1 开始的集序号，对应选集面板里的顺序）。"""
        try:
            target = int(number)
        except (TypeError, ValueError):
            return False
        return self.jump_to_index(target - 1)

    def jump_to_index(self, index: int) -> bool:
        if not 0 <= index < len(self._episodes):
            return False
        if index == self._episode_index and self._video_path is not None:
            self._sync_episode_ui()
            return True
        item = self._episodes[index]
        path = Path(str(item["path"]))
        if not path.is_file():
            self.console.write(f"这一集的文件不存在：{path}", "warn")
            self._sync_episode_ui()
            return False
        self._episode_index = index
        self._sync_episode_ui()
        ok = self._load_video(path)
        if ok:
            self.console.write(
                f"切换集数：{item.get('label') or item.get('name')}（{path.name}）",
                "info",
            )
        return ok

    # ------------------------------------------------------------------ 打开视频

    def open_video(self, raw_path: str | Path) -> bool:
        """单独打开一个视频（自动匹配同目录同名字幕，随后开始播放）。"""
        if not self._available:
            self.console.write("内置播放器不可用：缺少 QtMultimedia。" + _MULTIMEDIA_ERROR, "error")
            return False
        path = Path(str(raw_path).strip().strip('"').strip("'")).expanduser()
        if not path.is_absolute():
            path = path.resolve()
        if not path.is_file():
            self._set_sub_status(f"文件不存在：{path.name}", "warn")
            self.console.write(f"视频不存在：{path}", "warn")
            return False
        if path.suffix.lower() not in player_mod.VIDEO_EXTS:
            self._set_sub_status(
                f"只支持 MP4 / MKV：{path.name}", "warn"
            )
            self.console.write(
                f"不支持的视频格式：{path.name}（只支持 .mp4 / .mkv）", "warn"
            )
            return False
        # 已在当前播放列表里：同步到对应集数；否则改成单视频列表
        key = os.path.normcase(str(path))
        found = None
        for index, item in enumerate(self._episodes):
            if os.path.normcase(str(item.get("path") or "")) == key:
                found = index
                break
        self._close_popups()
        if found is not None:
            self._episode_index = found
            self._sync_episode_ui()
        else:
            self._work_title = ""
            self._work_id = ""
            self._work_meta = {}
            self._force_start_ms = None
            self._episodes = [
                {"path": path, "label": "当前视频", "name": path.name, "resume_ms": 0}
            ]
            self._episode_index = 0
            self._rebuild_episode_ui()
        return self._load_video(path)

    def _load_video(self, path: Path) -> bool:
        if not self._available or self.player is None:
            return False
        # 切走前把上一段的最后位置发给上层（先保存旧视频进度，再进入 loading）
        old_snapshot = self.current_progress()
        if old_snapshot is not None:
            self.progress_changed.emit(*old_snapshot)
        # 先切 loading：随后 player.stop() 触发的 StoppedState 不会当成用户停止
        # （否则快照会把刚发出的旧进度用 0 覆盖）
        self._set_play_state("loading")
        self._begin_loading()
        self._tick.stop()
        self._hud_timer.stop()
        self._resume_timer.stop()
        # 取消上一次的字幕后台扫描，避免旧任务继续占慢盘带宽
        self._sub_cancel.set()
        self._sub_cancel = threading.Event()
        self._load_gen += 1
        load_gen = self._load_gen
        self.player.stop()
        self.player.setSource(QUrl())
        self._video_path = path
        self._last_dir = str(path.parent)
        self._duration_ms = 0
        self._chapters = []
        self._sync_chapters_ui()
        self._track = None
        self._sub_choice = 0
        self._sub_paths = []
        self._embedded_tracks = []
        self._embedded_errors = []
        self._sub_user_choice = False
        self._sub_auto = False
        self._cached_image_cue = None
        self._cached_image = None
        self._sr_last_size = (0, 0)
        self._reset_fg_pair()
        if self.video.sr_surface is not None and self._sr_active:
            self.video.sr_surface.clear()
        self.seek_slider.setRange(0, 0)
        self._sync_position_ui(0)
        self._set_hud_visible(True, force=True)
        self.info_label.setText(f"{path.name} · 正在加载…")
        self.video.prepare_video()
        self._stop_sub_anim()
        self.video.overlay.set_text("")
        self.video.overlay.set_image(None)
        self._raise_hud()
        self._set_sub_status("正在检测字幕…", "muted")
        self._sync_subtitle_btn()
        # 内置章节（MKV / WebM Chapters）：通常在文件头附近，几百字节就能读完
        self._load_chapters(path)

        pending = 0
        if 0 <= self._episode_index < len(self._episodes):
            item = self._episodes[self._episode_index]
            if os.path.normcase(str(item.get("path") or "")) == os.path.normcase(str(path)):
                try:
                    pending = max(0, int(item.get("resume_ms") or 0))
                except (TypeError, ValueError):
                    pending = 0
        forced = self._force_start_ms
        self._force_start_ms = None
        self._pending_forced = False
        if forced is not None:
            # 书签 / 外部指定时间点：即使关闭了「自动续播」也强制跳到该位置
            pending = max(0, int(forced))
            self._pending_forced = True
        elif not bool(getattr(self.cfg, "player_resume_last", True)):
            # 设置里关闭「自动跳转到上次播放进度」时从头开始（播放进度仍记录）
            pending = 0
        self._pending_resume_ms = pending
        self._resume_applied = pending <= 0
        self.refresh_bookmarks()

        self._update_title_label()
        self._sync_center_play()

        # 先启动视频后端：字幕查找 / 内嵌轨扫描会读整块硬盘，交给后台任务
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.setPlaybackRate(self._speed)
        self.console.write(f"打开视频：{path}", "info")
        self.video_changed.emit(
            str(path), self._current_episode_label() or path.stem
        )
        self.player.play()
        self._start_subtitle_load(path, load_gen)
        return True

    def current_progress(self) -> tuple[str, int, int] | None:
        """当前视频可保存的进度 (路径, 位置ms, 时长ms)；加载中 / 无视频 / 出错返回 None。"""
        if self._closed or self._video_path is None or self.player is None:
            return None
        if self._play_state in ("loading", "idle", "error"):
            return None
        if not self._resume_applied and self._pending_resume_ms > 0:
            position = self._pending_resume_ms
        elif self._play_state == "ended":
            position = 0
        else:
            position = self.player.position()
        return (
            str(self._video_path),
            max(0, int(position)),
            max(0, int(self._duration_ms or 0)),
        )

    def _emit_current_progress(self) -> None:
        snapshot = self.current_progress()
        if snapshot is not None:
            self.progress_changed.emit(*snapshot)

    def _apply_pending_resume(self) -> None:
        """播放真正开始后，跳到上次保存的播放位置（临近结尾则从头播）。"""
        if self._resume_applied or self.player is None or self._video_path is None:
            return
        if self._pending_resume_ms <= 0:
            self._resume_applied = True
            return
        if self._play_state != "playing" or self._duration_ms <= 0:
            return
        target = int(self._pending_resume_ms)
        forced = self._pending_forced
        self._resume_applied = True
        self._pending_resume_ms = 0
        self._pending_forced = False
        if not forced and target >= max(0, self._duration_ms - 1500):
            return
        if self._duration_ms > 0:
            target = min(target, self._duration_ms)
        self.player.setPosition(target)
        self._sync_position_ui(target)
        self._update_subtitle(target)
        self._remember_current_resume(target)
        if forced:
            self.console.write(
                f"已跳转到书签时间点 {player_mod.format_ms(target)}", "info"
            )
        else:
            self.console.write(
                f"从 {player_mod.format_ms(target)} 继续播放", "info"
            )

    def _remember_current_resume(self, position_ms: int) -> None:
        if not 0 <= self._episode_index < len(self._episodes):
            return
        item = self._episodes[self._episode_index]
        if self._video_path is not None and os.path.normcase(
            str(item.get("path") or "")
        ) == os.path.normcase(str(self._video_path)):
            item["resume_ms"] = max(0, int(position_ms))

    # ------------------------------------------------------------------ 标题 / 信息

    def _current_episode_label(self) -> str:
        if 0 <= self._episode_index < len(self._episodes):
            return str(self._episodes[self._episode_index].get("label") or "")
        return ""

    def _tab_title_text(self) -> str:
        label = self._current_episode_label()
        base = self._work_title.strip()
        if base:
            if label and label != "当前视频":
                return f"{base} · {label}"
            return base
        if self._video_path is not None:
            return self._video_path.name
        return "视频播放"

    def _emit_tab_title(self) -> None:
        title = self._tab_title_text()
        tips = [title]
        if self._video_path is not None:
            tips.append(str(self._video_path))
        if len(self._episodes) > 1 and 0 <= self._episode_index < len(self._episodes):
            tips.append(f"第 {self._episode_index + 1} / {len(self._episodes)} 项")
        self._tab_title = title
        self.tab_title_changed.emit(title, "\n".join(tips))

    def _update_title_label(self) -> None:
        if self._work_title.strip():
            title = self._work_title.strip()
        elif self._video_path is not None:
            title = self._video_path.name
        else:
            title = "等待播放"
        self.title_label.setText(title)
        self.title_label.setToolTip(title)
        self._update_info()
        self._emit_tab_title()

    def _update_info(self) -> None:
        if self._video_path is None:
            self.info_label.setText("尚未打开视频")
            return
        if self._loading:
            self.info_label.setText(f"{self._video_path.name} · 正在加载…")
            self.info_label.setToolTip(str(self._video_path))
            return
        bits: list[str] = []
        label = self._current_episode_label()
        if label and label != "当前视频":
            bits.append(label)
        bits.append(self._video_path.name)
        if self._video_size[0] > 0 and self._video_size[1] > 0:
            bits.append(f"{self._video_size[0]}×{self._video_size[1]}")
        if self._sr_mode != superres.MODE_OFF and self._sr_active:
            bits.append(f"超分·{superres.mode_label(self._sr_mode)}")
        if self._fg_active:
            bits.append(
                f"补帧·{framegen.mode_label(self._fg_mode)} {framegen.fps_label(self._fg_fps)}"
            )
        text = " · ".join(bits)
        self.info_label.setText(text)
        self.info_label.setToolTip(str(self._video_path))

    # ------------------------------------------------------------------ 字幕

    def _forget_task(self, task: Task) -> None:
        if task in self._sub_tasks:
            self._sub_tasks.remove(task)

    def _start_subtitle_load(self, path: Path, gen: int) -> None:
        """后台收集字幕：同目录外挂字幕优先，其次容器内嵌文本 / PGS 字幕。

        分两段回报：外挂字幕先加载并尽快挂上，容器内嵌轨随后扫描；切集或关闭时
        ``_sub_cancel`` 置位，让慢盘上的全文件扫描尽早停下，旧结果按代际号丢弃。
        """
        cancel = self._sub_cancel
        task = Task()

        def job() -> object:
            subs = player_mod.find_subtitles(path)
            first = player_mod.load_track(subs[0]) if subs else None
            task.report(("external", subs, first))
            if cancel.is_set():
                return ("embedded", [])
            embedded = player_mod.read_embedded_subtitles(
                path, should_cancel=cancel.is_set
            )
            return ("embedded", embedded)

        def on_progress(payload) -> None:
            _kind, subs, first = payload
            if self._closed or gen != self._load_gen or cancel.is_set():
                return
            self._on_external_subtitles_ready(subs, first)

        def on_finished(payload) -> None:
            _kind, embedded = payload
            if self._closed or gen != self._load_gen or cancel.is_set():
                return
            self._on_embedded_subtitles_ready(embedded)

        task.set_fn(job)
        task.progress.connect(on_progress)
        task.finished.connect(on_finished)
        task.failed.connect(
            lambda message: self.console.write(f"字幕加载失败：{message}", "warn")
        )
        task.finished.connect(lambda _v, t=task: self._forget_task(t))
        task.failed.connect(lambda _m, t=task: self._forget_task(t))
        self._sub_tasks.append(task)
        task.start()

    def _on_external_subtitles_ready(
        self,
        subs: list[Path],
        first_track: player_mod.SubtitleTrack | None,
    ) -> None:
        self._sub_paths = list(subs)
        if self._sub_user_choice:
            self._sync_subtitle_btn()
            return
        if subs:
            self._sub_choice = 1
            if first_track is not None:
                self._apply_track(first_track, subs[0].name, auto=True)
            else:
                self._apply_subtitle(subs[0], auto=True)
        else:
            self._set_sub_status("正在检测内嵌字幕…", "muted")
            self._sync_subtitle_btn()

    def _on_embedded_subtitles_ready(
        self, embedded: list[player_mod.SubtitleTrack]
    ) -> None:
        usable = [track for track in embedded if track.ok]
        errors = [track for track in embedded if not track.ok]
        self._embedded_tracks = usable
        self._embedded_errors = errors
        if self._track is not None and self._track.ok:
            # 外挂字幕已挂上，仅刷新可选数量提示，不重复打日志
            self._apply_track(
                self._track,
                self._subtitle_label_at(self._sub_choice),
                auto=self._sub_auto,
                notify=False,
            )
        elif not self._sub_user_choice and self._sub_choice == 0 and usable:
            self._sub_choice = 1
            self._apply_embedded(usable[0], auto=True)
        elif not self._sub_user_choice and self._sub_choice == 0:
            self._track = None
            self._stop_sub_anim()
            self.video.overlay.set_text("")
            if errors:
                self._set_sub_status(
                    f"内嵌字幕暂不支持显示：{errors[0].error}", "warn"
                )
            else:
                self._set_sub_status(
                    "未找到同名字幕（.ass / .ssa / .srt / .vtt / .sup）", "muted"
                )
            self._sync_subtitle_btn()
        else:
            self._sync_subtitle_btn()

    def select_subtitle(self, index: int) -> None:
        """选择字幕：0 = 关闭；1..N 依次为外挂字幕文件、内嵌文本字幕轨。"""
        try:
            choice = int(index)
        except (TypeError, ValueError):
            return
        if choice > 0 and choice > self._subtitle_total():
            return
        self._sub_user_choice = True
        self._sub_choice = choice
        if choice <= 0:
            self._sub_auto = False
            self._track = None
            self._stop_sub_anim()
            self.video.overlay.set_text("")
            self.video.overlay.set_image(None)
            self._set_sub_status("字幕已关闭", "muted")
            self._sync_subtitle_btn()
            return
        external = len(self._sub_paths)
        if choice <= external:
            self._start_track_load(self._sub_paths[choice - 1], choice, self._load_gen)
        else:
            embedded = self._embedded_tracks[choice - external - 1]
            self._apply_embedded(embedded)

    def _start_track_load(self, path: Path, choice: int, gen: int) -> None:
        """后台解析选中的外挂字幕（大的 SUP / ASS 不阻塞界面）。"""
        task = Task(lambda: player_mod.load_track(path))

        def on_done(track) -> None:
            if (
                self._closed
                or gen != self._load_gen
                or choice != self._sub_choice
                or not self._sub_user_choice
            ):
                return
            self._apply_track(track, path.name, auto=False)

        task.finished.connect(on_done)
        task.failed.connect(
            lambda message: self.console.write(f"字幕加载失败：{message}", "warn")
        )
        task.finished.connect(lambda _v, t=task: self._forget_task(t))
        task.failed.connect(lambda _m, t=task: self._forget_task(t))
        self._sub_tasks.append(task)
        self._track = None
        self._sub_auto = False
        self._cached_image_cue = None
        self._cached_image = None
        self._stop_sub_anim()
        self.video.overlay.set_text("")
        self.video.overlay.set_image(None)
        self._set_sub_status(f"正在加载字幕：{path.name}…", "muted")
        self._sync_subtitle_btn()
        task.start()

    def _subtitle_extra_text(self) -> str:
        external = len(self._sub_paths)
        embedded = len(self._embedded_tracks)
        if external > 1 and not embedded:
            return f" · 同名字幕 {external} 个可选"
        if embedded > 1 and not external:
            return f" · 内嵌 {embedded} 轨可选"
        if external + embedded > 1:
            return f" · 可选字幕 {external + embedded} 个"
        return ""

    def _apply_subtitle(self, path: Path, *, auto: bool = False) -> None:
        track = player_mod.load_track(path)
        self._apply_track(track, path.name, auto=auto)

    def _apply_embedded(self, track: player_mod.SubtitleTrack, *, auto: bool = False) -> None:
        self._apply_track(track, track.display_name, auto=auto)

    def _apply_track(
        self,
        track: player_mod.SubtitleTrack,
        label: str,
        *,
        auto: bool = False,
        notify: bool = True,
    ) -> None:
        label = str(label or "").strip() or track.path.name
        self._track = track if track.ok else None
        self._sub_auto = bool(auto)
        self._cached_image_cue = None
        self._cached_image = None
        if not track.ok:
            self._set_sub_status(f"字幕解析失败：{label}", "warn")
            if notify:
                self.console.write(f"字幕解析失败：{label}：{track.error}", "warn")
            self._stop_sub_anim()
            self.video.overlay.set_text("")
            self.video.overlay.set_image(None)
            self._sync_subtitle_btn()
            return
        extra = self._subtitle_extra_text()
        prefix = "已自动挂载" if auto else "已切换"
        kind = track.kind.upper() or "字幕"
        self._set_sub_status(
            f"{prefix}：{label}（{kind} · {track.cue_count} 条）{extra}",
            "ok",
        )
        if notify:
            self.console.write(
                f"{prefix}字幕：{label}（{kind} · {track.cue_count} 条）",
                "ok",
            )
        self._sync_subtitle_btn()
        self._update_subtitle(self.player.position() if self.player else 0)

    def _stop_sub_anim(self) -> None:
        self._sub_frame_animated = False
        timer = getattr(self, "_sub_anim_timer", None)
        if timer is not None:
            timer.stop()

    def _sync_sub_anim_timer(self) -> None:
        timer = getattr(self, "_sub_anim_timer", None)
        if timer is None:
            return
        active = (
            not self._closed
            and self._sub_frame_animated
            and self._track is not None
            and self._play_state == "playing"
        )
        if active:
            if not timer.isActive():
                # 从暂停恢复时重置插值起点，否则暂停时长会被当成已播放进度
                self._sub_clock_time = time.monotonic()
                timer.start()
        elif timer.isActive():
            timer.stop()

    def _on_sub_anim_tick(self) -> None:
        if (
            self._closed
            or self._track is None
            or self._play_state != "playing"
            or not self._sub_frame_animated
        ):
            self._sub_anim_timer.stop()
            return
        rate = self._speed if self._speed > 0 else 1.0
        if self.player is not None:
            try:
                current = float(self.player.playbackRate())
                if current > 0:
                    rate = current
            except Exception:  # noqa: BLE001 - 后端异常时退回设定倍速
                pass
        elapsed = max(0.0, (time.monotonic() - self._sub_clock_time) * 1000.0 * rate)
        pos = int(self._sub_clock_ms + elapsed)
        if self._duration_ms and self._duration_ms > 0:
            pos = min(pos, int(self._duration_ms))
        self._update_subtitle(max(0, pos), sync_clock=False)

    def _update_subtitle(self, position_ms: int, *, sync_clock: bool = True) -> None:
        track = self._track
        if track is None:
            self._stop_sub_anim()
            self.video.overlay.set_text("")
            return
        if sync_clock:
            self._sub_clock_ms = max(0, int(position_ms))
            self._sub_clock_time = time.monotonic()
        if track.has_images:
            self._sub_frame_animated = False
            self._sync_sub_anim_timer()
            cue = track.image_at(position_ms)
            if cue is None:
                self.video.overlay.set_image(None)
                self.video.overlay.set_text("")
                return
            if cue is not self._cached_image_cue:
                try:
                    rgba = player_mod.decode_image_cue(cue)
                    image = QImage(
                        rgba,
                        int(cue.width),
                        int(cue.height),
                        int(cue.width) * 4,
                        QImage.Format.Format_RGBA8888,
                    ).copy()
                except Exception:  # noqa: BLE001 - 单帧图形字幕坏了只跳过该帧
                    image = None
                self._cached_image_cue = cue
                self._cached_image = image
            if self._cached_image is not None:
                self.video.overlay.set_image(
                    self._cached_image,
                    x=cue.x,
                    y=cue.y,
                    width=cue.width,
                    height=cue.height,
                    video_width=cue.video_width,
                    video_height=cue.video_height,
                )
            else:
                self.video.overlay.set_image(None)
                self.video.overlay.set_text("")
            return
        self.video.overlay.set_image(None)
        frame = track.frame_at(position_ms)
        self.video.overlay.set_frame(frame)
        self._sub_frame_animated = bool(frame.animated)
        self._sync_sub_anim_timer()

    # ------------------------------------------------------------------ 播放控制

    def play_pause(self) -> None:
        if not self._available or self.player is None:
            return
        if self._video_path is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        if self._duration_ms and self.player.position() >= self._duration_ms - 50:
            self.player.setPosition(0)
        self.player.play()

    def stop(self) -> None:
        if not self._available or self.player is None:
            return
        self._finish_loading()
        self._tick.stop()
        self._resume_timer.stop()
        self._pending_resume_ms = 0
        self._resume_applied = True
        self._remember_current_resume(0)
        # 先把进度清零发给上层并落盘，再切状态（避免状态信号先触发保存旧位置）
        if self._video_path is not None:
            self.progress_changed.emit(
                str(self._video_path), 0, max(0, int(self._duration_ms))
            )
        self.player.stop()
        self._set_play_state("stopped")
        self._sync_position_ui(0)
        self._update_subtitle(0)
        self._reset_fg_pair()
        self._fg_timer.stop()

    def _seek_to(self, position_ms: int) -> None:
        if not self._available or self.player is None:
            return
        target = max(0, int(position_ms))
        if self._duration_ms:
            target = min(target, self._duration_ms)
        self._resume_timer.stop()
        self._pending_resume_ms = 0
        self._resume_applied = True
        self.player.setPosition(target)
        self._sync_position_ui(target)
        self._update_subtitle(target)
        self._remember_current_resume(target)
        if self._fg_active:
            self._reset_fg_pair()
        if self._video_path is not None:
            self.progress_changed.emit(
                str(self._video_path), target, max(0, int(self._duration_ms))
            )

    def _seek_step_ms(self) -> int:
        seconds = player_mod.SEEK_SECONDS_DEFAULT
        if self.cfg is not None:
            seconds = player_mod.normalize_seek_seconds(
                getattr(self.cfg, "player_seek_seconds", seconds)
            )
        return int(seconds) * 1000

    def _nudge(self, delta_ms: int) -> None:
        if self.player is None or self._video_path is None:
            return
        target = max(0, self.player.position() + int(delta_ms))
        if self._duration_ms:
            target = min(target, self._duration_ms)
        self._seek_to(target)

    def set_speed(self, rate: float) -> None:
        try:
            value = float(rate)
        except (TypeError, ValueError):
            return
        if value <= 0:
            return
        self._speed = value
        if self.player is not None:
            self.player.setPlaybackRate(self._speed)
        self._fg_pacer.set_rate(self._speed)
        label = self._speed_label()
        self.speed_btn.setText(label)
        self.speed_btn.setToolTip(f"播放倍速：{label}（C 加速 / X 减速 / Z 重置）")

    def _step_speed(self, direction: int) -> bool:
        """在 SPEEDS 档位里切换到下一档（direction > 0 加速）/ 上一档（减速）。"""
        current = float(self._speed)
        rates = [rate for _label, rate in SPEEDS]
        if direction > 0:
            for rate in rates:
                if rate > current + 1e-6:
                    self.set_speed(rate)
                    return True
            return False
        for rate in reversed(rates):
            if rate < current - 1e-6:
                self.set_speed(rate)
                return True
        return False

    def speed_up(self) -> bool:
        """C：加速到下一个倍速档位（最高 2.0x）。"""
        return self._step_speed(1)

    def speed_down(self) -> bool:
        """X：减速到上一个倍速档位（最低 0.5x）。"""
        return self._step_speed(-1)

    def reset_speed(self) -> bool:
        """Z：倍速重置为 1.0x。"""
        if abs(float(self._speed) - 1.0) < 1e-6:
            return False
        self.set_speed(1.0)
        return True

    def _on_volume_changed(self, value: int) -> None:
        if self.audio is not None:
            self.audio.setVolume(max(0, min(100, int(value))) / 100.0)
            if value > 0 and self.audio.isMuted():
                self.audio.setMuted(False)
                self.mute_btn.blockSignals(True)
                self.mute_btn.setChecked(False)
                self.mute_btn.blockSignals(False)
                self._sync_icons()

    def _on_mute_toggled(self, muted: bool) -> None:
        if self.audio is not None:
            self.audio.setMuted(bool(muted))
        self.mute_btn.setToolTip("取消静音（M）" if muted else "静音（M）")
        self._sync_icons()

    # ------------------------------------------------------------------ 全屏

    def _toggle_fullscreen(self) -> None:
        self.fullscreen_requested.emit(not self._fullscreen_ui)

    def set_fullscreen_ui(self, active: bool) -> None:
        """主窗口进入 / 退出全屏后同步播放页：去掉页边距，控件仍悬浮视频内。"""
        active = bool(active)
        self._fullscreen_ui = active
        margin = 0 if active else 16
        top_margin = 0 if active else 14
        self._root_layout.setContentsMargins(margin, top_margin, margin, top_margin)
        self.video.setProperty("fullscreen", active)
        self._repolish(self.video)
        self.video.overlay.setGeometry(self.video.viewport().rect())
        radius = 0.0 if active else HUD_RADIUS
        self.top_hud.set_corner_radius(radius)
        self.bottom_hud.set_corner_radius(radius)
        self._sync_fullscreen_button()
        self._layout_video()
        self._layout_hud()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        if active and self._video_path is not None:
            self._on_user_activity()

    # ------------------------------------------------------------------ 书签

    def current_position_ms(self) -> int:
        """当前播放位置（毫秒）；尚未出帧时退回进度条当前位置。"""
        if self.player is None or self._play_state in ("loading", "idle", "error"):
            return max(0, int(self.seek_slider.value()))
        try:
            return max(0, int(self.player.position() or 0))
        except Exception:  # noqa: BLE001 - 后端异常时退回进度条
            return max(0, int(self.seek_slider.value()))

    def bookmark_meta(self) -> dict:
        """当前视频用于书签分组的元信息：动漫 / 季 / 集 / 作品 id。"""
        meta = dict(self._work_meta or {})
        path = self._video_path
        anime = str(meta.get("anime") or "").strip()
        if not anime:
            if self._work_title.strip():
                anime = self._work_title.strip()
            elif path is not None:
                anime = path.parent.name or path.stem
        season = str(meta.get("season") or "").strip() or "正片"
        try:
            season_index = max(0, int(meta.get("season_index") or 0))
        except (TypeError, ValueError):
            season_index = 0
        episode = self._current_episode_label().strip()
        if not episode or episode == "当前视频":
            episode = path.name if path is not None else ""
        return {
            "anime": anime,
            "season": season,
            "season_index": season_index,
            "episode": episode,
            "work_id": self._work_id or str(meta.get("work_id") or ""),
        }

    def refresh_bookmarks(self) -> None:
        """重新读取当前视频的书签并刷新进度条刻度（换集 / 外部增删改后调用）。"""
        if self._video_path is None:
            self.seek_slider.set_bookmarks([])
            self._hide_bookmark_tip()
            return
        items = self.bookmarks.bookmarks_for_video(str(self._video_path))
        self.seek_slider.set_bookmarks(items)
        self._hide_bookmark_tip()

    def pause_for_dialog(self) -> bool:
        """模态窗口打开前暂停正在播放的视频，返回关闭后是否需要恢复播放。"""
        if self.player is None:
            return False
        playing = self._play_state == "playing" or (
            self.player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState
        )
        if playing:
            self.player.pause()
            self._set_play_state("paused")
        return playing

    def resume_after_dialog(self, was_playing: bool) -> None:
        """模态窗口关闭后恢复此前的播放状态（原本暂停则保持暂停）。"""
        if was_playing and self.player is not None:
            self.player.play()

    def open_bookmark_dialog(self) -> None:
        """弹出「添加书签」窗口：锁定当前视频与时间点，填写标签与说明备注。"""
        if not self._available or self.player is None:
            self.console.write("添加书签失败：内置播放器不可用（缺少 QtMultimedia）。", "warn")
            return
        if self._video_path is None:
            self.console.write("请先打开视频再添加书签。", "warn")
            return
        if self._play_state in ("loading", "idle", "error"):
            self.console.write("视频尚未加载完成，暂时不能添加书签。", "warn")
            return
        self._on_user_activity()
        was_playing = self.pause_for_dialog()
        position = self.current_position_ms()
        if self._duration_ms:
            position = min(position, self._duration_ms)
        meta = self.bookmark_meta()
        dialog = BookmarkEditDialog(
            self.bookmarks,
            self,
            video_path=str(self._video_path),
            position_ms=position,
            meta=meta,
        )
        try:
            accepted = dialog.exec() == BookmarkEditDialog.DialogCode.Accepted
        finally:
            self.resume_after_dialog(was_playing)
        if not accepted:
            return
        result = dialog.result_bookmark or {}
        clock = str(result.get("clock_text") or bookmarks_mod.format_clock(position))
        tags = " / ".join(result.get("tags") or [])
        self.console.write(
            f"已添加书签：{meta.get('anime') or ''} {meta.get('episode') or ''} · {clock}"
            + (f" · {tags}" if tags else ""),
            "ok",
        )
        self.refresh_bookmarks()
        self.bookmarks_changed.emit()

    def _on_bookmark_hovered(self, bookmark, x_local: float) -> None:
        """鼠标悬浮到进度条书签刻度上：在刻度上方显示标签 / 备注 / 时间点详情。"""
        if bookmark is None or not self._hud_visible:
            self._hide_bookmark_tip()
            return
        self.bookmark_tip.set_bookmark(bookmark)
        self._place_bookmark_tip(float(x_local))

    def _place_bookmark_tip(self, x_local: float) -> None:
        """把进度条刻度详情浮层摆到刻度上方（放不下时改到下方）。"""
        viewport = self.video.viewport()
        tip = self.bookmark_tip
        tip.adjustSize()
        origin = self.seek_slider.mapTo(viewport, QPoint(int(round(float(x_local))), 0))
        x = origin.x() - tip.width() // 2
        x = max(8, min(max(8, viewport.width() - tip.width() - 8), x))
        y = origin.y() - tip.height() - 10
        if y < 8:
            y = origin.y() + self.seek_slider.height() + 6
        tip.move(int(x), int(y))
        tip.show()
        tip.raise_()

    def _hide_bookmark_tip(self) -> None:
        tip = getattr(self, "bookmark_tip", None)
        if tip is not None and tip.isVisible():
            tip.hide()

    # ------------------------------------------------------------------ 键盘快捷键

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = event.key()
        plain = not (
            event.modifiers()
            & ~(Qt.KeyboardModifier.NoModifier | Qt.KeyboardModifier.KeypadModifier)
        )
        handled = True
        if key == Qt.Key.Key_Space:
            self.play_pause()
        elif key == Qt.Key.Key_Left:
            self._nudge(-self._seek_step_ms())
        elif key == Qt.Key.Key_Right:
            self._nudge(self._seek_step_ms())
        elif key == Qt.Key.Key_Up:
            self.volume_slider.setValue(self.volume_slider.value() + 5)
        elif key == Qt.Key.Key_Down:
            self.volume_slider.setValue(self.volume_slider.value() - 5)
        elif key == Qt.Key.Key_M and plain:
            self.mute_btn.toggle()
        elif key == Qt.Key.Key_F and plain:
            self._toggle_fullscreen()
        elif key == Qt.Key.Key_Escape and self._fullscreen_ui:
            self.fullscreen_requested.emit(False)
        elif key == Qt.Key.Key_N and plain:
            self.next_episode()
        elif key == Qt.Key.Key_P and plain:
            self.previous_episode()
        elif key == Qt.Key.Key_C and plain:
            self.speed_up()
        elif key == Qt.Key.Key_X and plain:
            self.speed_down()
        elif key == Qt.Key.Key_Z and plain:
            self.reset_speed()
        elif key == Qt.Key.Key_T and plain:
            self.open_bookmark_dialog()
        else:
            handled = False
        if handled:
            self._on_user_activity()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 播放器信号

    def _on_tick(self) -> None:
        if self.player is not None and self.player.playbackState() == (
            QMediaPlayer.PlaybackState.PlayingState
        ):
            self._on_position_changed(self.player.position())

    def _on_position_changed(self, position_ms: int) -> None:
        if self._closed:
            return
        if (
            self._loading
            and not self._sr_active
            and self._video_path is not None
            and int(position_ms) > 0
        ):
            self._finish_loading()
        if not self.seek_slider.isSliderDown():
            self._sync_position_ui(position_ms)
        self._update_subtitle(position_ms)
        if self._video_path is None:
            return
        if not self._resume_applied and self._pending_resume_ms > 0:
            if self._play_state == "playing" and not self._resume_timer.isActive():
                self._resume_timer.start()
            return
        if self._play_state in ("loading", "idle", "ended"):
            return
        pos = max(0, int(position_ms))
        self._remember_current_resume(pos)
        self.progress_changed.emit(
            str(self._video_path), pos, max(0, int(self._duration_ms))
        )

    def _sync_position_ui(self, position_ms: int) -> None:
        pos = max(0, int(position_ms))
        if self._duration_ms:
            pos = min(pos, self._duration_ms)
        self._updating_slider = True
        try:
            self.seek_slider.setValue(pos)
        finally:
            self._updating_slider = False
        self._update_time_label(pos)

    def _update_time_label(self, position_ms: int) -> None:
        self.time_label.setText(
            f"{player_mod.format_ms(position_ms)} / {player_mod.format_ms(self._duration_ms)}"
        )

    def _on_slider_value_changed(self, value: int) -> None:
        if self._updating_slider:
            return
        self._update_time_label(value)

    def _on_duration_changed(self, duration_ms: int) -> None:
        if self._closed:
            return
        self._duration_ms = max(0, int(duration_ms))
        self.seek_slider.setRange(0, self._duration_ms)
        self._sync_position_ui(self.player.position() if self.player else 0)
        if (
            not self._resume_applied
            and self._pending_resume_ms > 0
            and self._play_state == "playing"
            and not self._resume_timer.isActive()
        ):
            self._resume_timer.start()
        self._update_info()

    def _on_state_changed(self, state) -> None:
        if self._closed:
            self._tick.stop()
            self._resume_timer.stop()
            self._fg_timer.stop()
            return
        was_playing = self._play_state == "playing"
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._tick.start()
            self._set_play_state("playing")
            if not was_playing and self._fg_active:
                self._reset_fg_pair()
            if not self._resume_applied and self._pending_resume_ms > 0:
                self._resume_timer.start()
            self._maybe_finish_normal_loading()
        elif state == QMediaPlayer.PlaybackState.PausedState:
            self._tick.stop()
            self._emit_current_progress()
            self._set_play_state("paused")
        else:
            self._tick.stop()
            if self._play_state not in ("loading", "error"):
                self._finish_loading()
                self._set_play_state("stopped")
        self._update_fg_timer()
        self._sync_sub_anim_timer()

    def _on_media_status_changed(self, status) -> None:
        if self._closed:
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._finish_loading()
            self._tick.stop()
            self._fg_timer.stop()
            self._resume_timer.stop()
            self._pending_resume_ms = 0
            self._resume_applied = True
            self._remember_current_resume(0)
            # 播完记 0，且先于 ended 状态信号发出，保存的进度不会留在结尾
            if self._video_path is not None:
                self.progress_changed.emit(
                    str(self._video_path), 0, max(0, int(self._duration_ms))
                )
            self._set_play_state("ended")
            self._stop_sub_anim()
            self.video.overlay.set_text("")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._finish_loading()
            self._tick.stop()
            self._set_play_state("error")
            self.info_label.setText("无法播放：文件损坏或编码不受支持")
            self.console.write(
                f"无法播放：{self._video_path.name if self._video_path else ''}"
                f"（{self.player.errorString() or '不支持的媒体'}）",
                "error",
            )
        elif status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            if status == QMediaPlayer.MediaStatus.BufferingMedia:
                # 播放中慢盘读不过来也会进入缓冲：显示加载界面，等缓冲完成 / 新帧到来再收起
                if (
                    not self._loading
                    and self._video_path is not None
                    and self._play_state == "playing"
                    and not self._closed
                ):
                    self._begin_loading()
            elif (
                status == QMediaPlayer.MediaStatus.BufferedMedia
                and not self._sr_active
            ):
                self._finish_loading()
            if (
                not self._resume_applied
                and self._pending_resume_ms > 0
                and self._play_state == "playing"
                and not self._resume_timer.isActive()
            ):
                self._resume_timer.start()
            self._update_info()

    def _on_error(self, error, error_string: str = "") -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._finish_loading()
        self._tick.stop()
        self._stop_sub_anim()
        self._set_play_state("error")
        message = error_string or str(error)
        self.info_label.setText(f"播放失败：{message}")
        self.console.write(f"播放失败：{message}", "error")

    def _on_metadata_changed(self) -> None:
        self._update_info()

    def _on_video_size_changed(self, width: int, height: int) -> None:
        self._video_size = (width, height)
        self._layout_video()
        self._layout_hud()
        if self._loading and not self._sr_active:
            # 普通输出收到首帧原生尺寸，说明画面已经解码出来
            self._finish_loading()
        self._update_info()

    # ------------------------------------------------------------------ 页面生命周期

    def pause_playback(self) -> None:
        """手动暂停（切换工具页不再自动调用：播放页常驻后台继续运行）。"""
        if self.player is not None and self._video_path is not None:
            if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self.player.pause()

    def shutdown(self) -> None:
        self._tick.stop()
        self._fg_timer.stop()
        self._stop_sub_anim()
        self._hud_timer.stop()
        self._resume_timer.stop()
        self._finish_loading()
        self._loading_guard.stop()
        self._emit_current_progress()
        self._reset_fg_pair()
        # 关闭后播放器 stop() 仍可能排队发 positionChanged(0) / stateChanged：
        # 必须先标记已关闭，否则会把刚保存的进度覆盖成 0
        self._closed = True
        self._sub_cancel.set()
        self._load_gen += 1
        if self.video.sr_surface is not None:
            self.video.sr_surface.clear()
        if self.player is not None:
            try:
                self.player.stop()
                self.player.setSource(QUrl())
            except Exception:  # noqa: BLE001 - 退出时别被播放器卡住
                pass

    # ------------------------------------------------------------------ 拖放视频

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in (
                    player_mod.VIDEO_EXTS
                ):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.suffix.lower() in player_mod.VIDEO_EXTS:
                event.acceptProposedAction()
                self.open_video(path)
                return
        event.ignore()
