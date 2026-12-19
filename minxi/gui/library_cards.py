"""动漫仓库工具页（方案 B · 情报卡）。

卡片是自绘控件 ``WorkCard``：左边 92 px 封面 + 左上角类型角标（番剧 / 剧场版），
右边标题、原名、四格数据条（正片 / 字幕 / 资源 / 附属）与元数据状态行。
所有颜色都在绘制时从 ``theme`` 读取当前模式令牌，切夜航 / 白昼只需 ``update()``。

``CardsPage`` 负责顶部类型筛选（全部 / 番剧 / 剧场版）、两列（窄窗一列）卡片网格、
空状态与封面缓存；``WarehouseView`` 是独立的左侧导航工具页，读取已构建的索引，
双击卡片跳转到「动漫管理」页看资源明细，右键可打开目录或编辑 Bangumi 元数据。
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import library as library_mod
from ..core import watch as watch_mod
from . import theme

CARD_HEIGHT = 153
CARD_RADIUS = 14.0
COVER_W = 92
COVER_H = 129
_GRID_GAP = 14
_TWO_COLUMN_MIN = 760

_ALIGN_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
_ALIGN_RIGHT = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
_ALIGN_CENTER = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

# 封面上的玻璃角标 / 缺封面底图不随主题变化：压在图片上恒为深色底 + 浅色字
_GLASS_BG = QColor(8, 13, 19, 173)
_GLASS_LINE = QColor(255, 255, 255, 44)
_GLASS_TEXT = QColor("#F2F7FB")
_ICON_TV = QColor("#6FE6CF")
_ICON_MOVIE = QColor("#F8C97B")
_FALLBACK_TOP = QColor("#111C27")
_FALLBACK_BOTTOM = QColor("#0C131B")

_COVER_CACHE: dict[tuple, QPixmap | None] = {}
_COVER_CACHE_LIMIT = 160


# ------------------------------------------------------------------ 显示字段


def _ai_of(work: dict) -> dict:
    ai = work.get("ai")
    return ai if isinstance(ai, dict) else {}


def display_title(work: dict) -> str:
    """卡片主标题：优先 AI 翻译的中文标题，退回作品标题 / 文件夹名。

    多季拆出来的季度作品若标题里还没带季名（例如 AI 只给了系列名），补上
    ``season_label``，保证仓库里每一季的卡片能区分开。
    """
    title = str(_ai_of(work).get("title_zh") or "").strip()
    title = title or str(work.get("title") or work.get("folder") or "").strip() or "（未命名）"
    label = str(work.get("season_label") or "").strip()
    if label and label.casefold() not in title.casefold():
        title = f"{title} {label}"
    return title


def display_orig(work: dict) -> str:
    """卡片副标题：优先 AI 的日文原名，再退回 Bangumi 原名 / 罗马音 / 英文名。"""
    ai = _ai_of(work)
    meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
    title = display_title(work)
    for candidate in (
        ai.get("title_ja"),
        meta.get("name"),
        ai.get("title_romaji"),
        ai.get("title_en"),
    ):
        text = str(candidate or "").strip()
        if text and text != title:
            return text
    return ""


def unit_text(stats: dict) -> str:
    """正片一格的数字：番剧按集，剧场版按部。"""
    episodes = int(stats.get("episode_count") or 0)
    movies = int(stats.get("movie_count") or 0)
    videos = int(stats.get("video_count") or 0)
    if episodes > 0:
        return f"{episodes} 集"
    if movies > 0:
        return f"{movies} 部"
    if videos > 0:
        return f"{videos} 个视频"
    return "—"


def _monogram(title: str) -> str:
    text = title.strip()
    if not text:
        return "?"
    head = text[:2]
    if head.isascii() and head.isalpha():
        return head
    return text[0]


def _score_text(meta: dict) -> str:
    raw = meta.get("score")
    if raw in (None, ""):
        return ""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return str(raw)
    if value <= 0:
        return ""
    return f"{value:.1f}"


def _cover_pixmap(path: Path, width: int, height: int, dpr: float) -> QPixmap | None:
    """按需加载并缓存封面：等比铺满 + 居中裁切，按设备像素比缩放保证清晰。"""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return None
    key = (str(path), mtime, width, height, round(dpr, 2))
    if key in _COVER_CACHE:
        return _COVER_CACHE[key]
    source = QPixmap(str(path))
    if source.isNull():
        _COVER_CACHE[key] = None
        return None
    target_w = max(1, int(round(width * dpr)))
    target_h = max(1, int(round(height * dpr)))
    scaled = source.scaled(
        target_w,
        target_h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    if scaled.width() != target_w or scaled.height() != target_h:
        left = max(0, (scaled.width() - target_w) // 2)
        top = max(0, (scaled.height() - target_h) // 2)
        scaled = scaled.copy(left, top, target_w, target_h)
    scaled.setDevicePixelRatio(dpr)
    if len(_COVER_CACHE) >= _COVER_CACHE_LIMIT:
        _COVER_CACHE.clear()
    _COVER_CACHE[key] = scaled
    return scaled


def _draw_type_icon(painter: QPainter, x: float, y: float, size: float, category: str, color: QColor) -> None:
    painter.save()
    painter.translate(x, y)
    painter.scale(size / 16.0, size / 16.0)
    pen = QPen(color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if category == library_mod.CATEGORY_MOVIE:
        painter.drawRoundedRect(QRectF(2, 3, 12, 10), 1.6, 1.6)
        play = QPainterPath()
        play.moveTo(6.6, 5.8)
        play.lineTo(10.4, 8.0)
        play.lineTo(6.6, 10.2)
        play.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(play)
    else:
        painter.drawRoundedRect(QRectF(2, 3, 12, 8.5), 1.6, 1.6)
        painter.drawLine(QPointF(5.5, 14), QPointF(10.5, 14))
        painter.drawLine(QPointF(8, 11.5), QPointF(8, 14))
    painter.restore()


def _draw_star(painter: QPainter, cx: float, cy: float, radius: float, color: QColor) -> None:
    path = QPainterPath()
    for index in range(10):
        angle = -math.pi / 2 + index * math.pi / 5
        reach = radius if index % 2 == 0 else radius * 0.45
        point = QPointF(cx + math.cos(angle) * reach, cy + math.sin(angle) * reach)
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    painter.fillPath(path, color)


# ------------------------------------------------------------------ 卡片


class HistoryChip(QWidget):
    """观看历史里的一条：作品名 / 集数 · 上次进度 + 细进度条，点击继续播放。"""

    clicked = Signal(str, str)  # work_id, video path

    WIDTH = 216
    HEIGHT = 50

    def __init__(self, entry: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = dict(entry)
        self.work_id = str(entry.get("work_id") or "")
        self.path = str(entry.get("path") or "")
        self.title = str(entry.get("title") or "").strip() or "（未命名）"
        self.episode = str(entry.get("episode_label") or "").strip() or "正片"
        self.position_ms = int(entry.get("position_ms") or 0)
        self.duration_ms = int(entry.get("duration_ms") or 0)
        self._hovered = False
        self._pressed = False
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(self._tooltip())

    def _tooltip(self) -> str:
        pos = watch_mod.format_clock(self.position_ms)
        dur = watch_mod.format_clock(self.duration_ms) if self.duration_ms else "--:--:--"
        return (
            f"{self.title}\n"
            f"{self.episode} · 上次看到 {pos} / {dur}\n"
            "点击继续播放"
        )

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
        )
        width = float(self.width())
        height = float(self.height())
        body = QPainterPath()
        body.addRoundedRect(QRectF(0.5, 0.5, width - 1.0, height - 1.0), 9.0, 9.0)
        painter.fillPath(body, theme.qc("PANEL"))
        border = theme.qc("TEAL") if (self._hovered or self._pressed) else theme.qc("LINE_2")
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(body)

        # 左侧播放圆标
        cx, cy = 21.0, height / 2.0 - 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qc("TEAL"))
        painter.drawEllipse(QPointF(cx, cy), 10.5, 10.5)
        painter.setBrush(theme.qc("TEAL_INK"))
        painter.drawPolygon(
            [
                QPointF(cx - 3.0, cy - 4.8),
                QPointF(cx + 4.8, cy),
                QPointF(cx - 3.0, cy + 4.8),
            ]
        )

        text_x = 37.0
        text_w = max(24.0, width - text_x - 10.0)
        title_font = theme.ui_font(11.5, 600)
        painter.setFont(title_font)
        painter.setPen(theme.qc("TEXT"))
        painter.drawText(
            QRectF(text_x, 6.0, text_w, 17.0),
            _ALIGN_LEFT,
            QFontMetrics(title_font).elidedText(
                self.title, Qt.TextElideMode.ElideRight, int(text_w)
            ),
        )
        sub_font = theme.ui_font(10, 500)
        painter.setFont(sub_font)
        painter.setPen(theme.qc("MUTED"))
        sub_text = f"{self.episode} · {watch_mod.format_clock(self.position_ms)}"
        painter.drawText(
            QRectF(text_x, 24.0, text_w, 14.0),
            _ALIGN_LEFT,
            QFontMetrics(sub_font).elidedText(
                sub_text, Qt.TextElideMode.ElideRight, int(text_w)
            ),
        )

        # 底部细进度条
        bar_x = 10.0
        bar_w = max(1.0, width - 20.0)
        bar_y = height - 6.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qc("LINE_2"))
        painter.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, 2.4), 1.2, 1.2)
        if self.duration_ms > 0 and self.position_ms > 0:
            ratio = max(0.0, min(1.0, self.position_ms / float(self.duration_ms)))
            if ratio > 0:
                painter.setBrush(theme.qc("TEAL"))
                painter.drawRoundedRect(
                    QRectF(bar_x, bar_y, max(2.0, bar_w * ratio), 2.4), 1.2, 1.2
                )
        painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            was_inside = self.rect().contains(event.position().toPoint())
            self._pressed = False
            self.update()
            if was_inside:
                self.clicked.emit(self.work_id, self.path)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class WorkCard(QWidget):
    """方案 B 情报卡：左图右文，单卡信息量最大。"""

    clicked = Signal(str)
    activated = Signal(str)
    menu_requested = Signal(str, object)

    def __init__(self, work: dict, index_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.work = work
        self.work_id = str(work.get("id") or "")
        self._hovered = False
        self._selected = False

        ai = _ai_of(work)
        meta = work.get("metadata") if isinstance(work.get("metadata"), dict) else {}
        stats = work.get("stats") if isinstance(work.get("stats"), dict) else {}
        self.category = (
            library_mod.CATEGORY_MOVIE
            if work.get("category") == library_mod.CATEGORY_MOVIE
            else library_mod.CATEGORY_TV
        )
        self.title = display_title(work)
        self.orig = display_orig(work)
        self.monogram = _monogram(self.title)
        self.unit = unit_text(stats)
        self.res_count = int(stats.get("resource_count") or 0)
        self.acc_count = int(stats.get("accessory_count") or 0)
        self.sub_have = int(stats.get("subtitle_video_count") or 0)
        self.sub_total = int(stats.get("video_count") or 0)
        if self.sub_total > 0:
            self.sub_text = f"{self.sub_have}/{self.sub_total}"
            if self.sub_have >= self.sub_total:
                self.sub_state = "full"
            elif self.sub_have > 0:
                self.sub_state = "partial"
            else:
                self.sub_state = "zero"
        else:
            self.sub_text = "—"
            self.sub_state = "zero"
        self.matched = bool(meta.get("id"))
        self.score = _score_text(meta) if self.matched else ""
        self.date = str(meta.get("date") or "").strip() if self.matched else ""
        self.bgm_id = meta.get("id") if self.matched else ""
        size = float(stats.get("total_size") or 0)
        self.size_text = library_mod.human_size(size) if size > 0 else "—"
        self.cover_file = library_mod.cover_path(index_path, meta) if self.matched else None

        self.setFixedHeight(CARD_HEIGHT)
        self.setMinimumWidth(300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self._build_tooltip(work, meta, ai, stats))

    # -- 交互

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(460, CARD_HEIGHT)

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.work_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.work_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.menu_requested.emit(self.work_id, event.globalPos())
        event.accept()

    # -- 提示

    def _build_tooltip(self, work: dict, meta: dict, ai: dict, stats: dict) -> str:
        lines = [self.title]
        if self.orig:
            lines.append(self.orig)
        lines.append(f"文件夹：{work.get('path', '')}")
        if work.get("series_title"):
            label = str(work.get("season_label") or "").strip()
            lines.append(
                f"系列：{work['series_title']}"
                + (f" · 当前 {label}" if label else "")
                + "（单击详情可切换各季）"
            )
        lines.append(
            f"正片 {self.unit} · 资源 {self.res_count} · 附属 {self.acc_count} · 体积 {self.size_text}"
        )
        if self.sub_total:
            lines.append(f"有字幕的视频 {self.sub_have} / {self.sub_total}")
        if self.matched:
            bits = [f"Bangumi #{self.bgm_id}"]
            if meta.get("name_cn"):
                bits.append(str(meta["name_cn"]))
            if self.score:
                bits.append(f"评分 {self.score}")
            if self.date:
                bits.append(self.date)
            lines.append(" · ".join(bits))
        else:
            lines.append("元数据：未匹配（右键「编辑元数据…」可手动绑定）")
        if ai:
            titles = [str(ai.get(k) or "").strip() for k in ("title_ja", "title_romaji", "title_en")]
            titles = [t for t in titles if t]
            if titles:
                lines.append("AI 标题：" + " / ".join(titles))
        if int(stats.get("unknown_count") or 0):
            lines.append(f"有 {stats['unknown_count']} 个未知类型视频，可用「构建（AI）」纠正")
        lines.append("单击查看详情 · 双击到「动漫管理」页查看资源明细 · 右键更多")
        return "\n".join(lines)

    # -- 绘制

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        width = float(self.width())
        height = float(self.height())
        body = QPainterPath()
        body.addRoundedRect(QRectF(0, 0, width, height), CARD_RADIUS, CARD_RADIUS)
        painter.fillPath(body, theme.qc("PANEL"))

        if self._selected:
            border = theme.qc("TEAL")
            border_width = 1.4
        elif self._hovered:
            border = QColor(theme.qc("TEAL"))
            border.setAlphaF(0.55)
            border_width = 1.0
        else:
            border = theme.qc("CARD_LINE")
            border_width = 1.0
        inset = 0.5 + (border_width - 1.0) / 2.0
        painter.setPen(QPen(border, border_width))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(inset, inset, width - 2 * inset, height - 2 * inset),
            CARD_RADIUS - inset,
            CARD_RADIUS - inset,
        )

        cover = QRectF(12, 12, COVER_W, COVER_H)
        self._paint_cover(painter, cover)
        self._paint_badge(painter, cover)

        info_x = cover.right() + 14.0
        info_w = width - info_x - 14.0
        if info_w <= 24:
            painter.end()
            return
        self._paint_header(painter, info_x, info_w)
        self._paint_stats(painter, info_x, info_w, height)
        self._paint_footer(painter, info_x, info_w, height)
        painter.end()

    def _paint_cover(self, painter: QPainter, cover: QRectF) -> None:
        pixmap = None
        if self.cover_file is not None:
            try:
                dpr = float(self.devicePixelRatioF() or 1.0)
            except AttributeError:
                dpr = 1.0
            pixmap = _cover_pixmap(self.cover_file, COVER_W, COVER_H, dpr)
        clip = QPainterPath()
        clip.addRoundedRect(cover, 10, 10)
        painter.save()
        painter.setClipPath(clip)
        if pixmap is not None:
            painter.drawPixmap(cover.toRect(), pixmap)
        else:
            gradient = QLinearGradient(cover.topLeft(), cover.bottomRight())
            gradient.setColorAt(0.0, _FALLBACK_TOP)
            gradient.setColorAt(1.0, _FALLBACK_BOTTOM)
            painter.fillRect(cover, gradient)
            glow = QColor(_ICON_MOVIE if self.category == library_mod.CATEGORY_MOVIE else _ICON_TV)
            center = QPointF(
                cover.left() + cover.width() * 0.18, cover.top() + cover.height() * 0.06
            )
            radial = QRadialGradient(center, cover.width() * 1.05)
            glow_center = QColor(glow)
            glow_center.setAlphaF(0.30)
            glow_edge = QColor(glow)
            glow_edge.setAlphaF(0.0)
            radial.setColorAt(0.0, glow_center)
            radial.setColorAt(1.0, glow_edge)
            painter.fillRect(cover, radial)

            mono_size = 34 if len(self.monogram) > 1 else 42
            mono_font = theme.ui_font(mono_size, 800)
            painter.setFont(mono_font)
            mono_color = QColor(232, 240, 246, 40)
            painter.setPen(mono_color)
            painter.drawText(
                QRectF(cover.left(), cover.top() - 6, cover.width(), cover.height() - 10),
                int(Qt.AlignmentFlag.AlignCenter),
                self.monogram,
            )
            note_font = theme.ui_font(9, 500, spacing=0.8)
            painter.setFont(note_font)
            painter.setPen(QColor(232, 240, 246, 88))
            painter.drawText(
                QRectF(cover.left(), cover.bottom() - 26, cover.width(), 16),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                "暂无封面",
            )
        painter.restore()

    def _paint_badge(self, painter: QPainter, cover: QRectF) -> None:
        is_movie = self.category == library_mod.CATEGORY_MOVIE
        label = "剧场版" if is_movie else "番剧"
        icon_color = _ICON_MOVIE if is_movie else _ICON_TV
        font = theme.ui_font(10, 600)
        metrics = QFontMetrics(font)
        text_w = metrics.horizontalAdvance(label)
        icon_size = 9.0
        gap = 3.0
        pad = 6.0
        height = 20.0
        width = pad * 2 + icon_size + gap + text_w
        left = cover.left() + 6.0
        top = cover.top() + 6.0
        rect = QRectF(left, top, width, height)
        painter.setPen(QPen(_GLASS_LINE, 1.0))
        painter.setBrush(_GLASS_BG)
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        _draw_type_icon(
            painter, left + pad, top + (height - icon_size) / 2.0, icon_size, self.category, icon_color
        )
        painter.setFont(font)
        painter.setPen(_GLASS_TEXT)
        painter.drawText(
            QRectF(left + pad + icon_size + gap, top, text_w + 2, height), _ALIGN_LEFT, label
        )

    def _paint_header(self, painter: QPainter, ix: float, iw: float) -> None:
        right = ix + iw
        if self.matched and self.score:
            score_font = theme.ui_font(12, 700)
            score_metrics = QFontMetrics(score_font)
            score_w = score_metrics.horizontalAdvance(self.score)
            star = 9.0
            gap = 3.0
            total = star + gap + score_w
            start = right - total
            accent = theme.qc("AMBER")
            _draw_star(painter, start + star / 2.0, 21.0, 4.4, accent)
            painter.setFont(score_font)
            painter.setPen(accent)
            painter.drawText(QRectF(start + star + gap, 11.0, score_w + 3, 20.0), _ALIGN_LEFT, self.score)
            title_right = start - 10.0
        elif not self.matched:
            pill_font = theme.ui_font(11, 600)
            pill_metrics = QFontMetrics(pill_font)
            text = "未匹配"
            pill_w = pill_metrics.horizontalAdvance(text) + 14.0
            pill_h = 20.0
            pill_x = right - pill_w
            pill_y = 11.0
            accent = theme.qc("AMBER")
            fill = QColor(accent)
            fill.setAlphaF(0.10 if theme.is_light() else 0.16)
            line = QColor(accent)
            line.setAlphaF(0.40)
            painter.setPen(QPen(line, 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(
                QRectF(pill_x + 0.5, pill_y + 0.5, pill_w - 1.0, pill_h - 1.0), 6, 6
            )
            painter.setFont(pill_font)
            painter.setPen(accent)
            painter.drawText(QRectF(pill_x, pill_y, pill_w, pill_h), _ALIGN_CENTER, text)
            title_right = pill_x - 10.0
        else:
            title_right = right

        title_font = theme.ui_font(15, 600)
        title_width = max(24.0, title_right - ix)
        painter.setFont(title_font)
        painter.setPen(theme.qc("TEXT"))
        painter.drawText(
            QRectF(ix, 10.0, title_width, 22.0),
            _ALIGN_LEFT,
            QFontMetrics(title_font).elidedText(self.title, Qt.TextElideMode.ElideRight, int(title_width)),
        )

        if self.orig:
            orig_font = theme.ui_font(11, 400)
            painter.setFont(orig_font)
            painter.setPen(theme.qc("MUTED"))
            painter.drawText(
                QRectF(ix, 33.0, iw, 16.0),
                _ALIGN_LEFT,
                QFontMetrics(orig_font).elidedText(self.orig, Qt.TextElideMode.ElideRight, int(iw)),
            )

    def _paint_stats(self, painter: QPainter, ix: float, iw: float, height: float) -> None:
        if self.sub_state == "full":
            sub_color = theme.qc("TEAL")
        elif self.sub_state == "partial":
            sub_color = theme.qc("AMBER")
        else:
            sub_color = theme.qc("FAINT")
        cells = (
            (self.unit, "正片", theme.qc("TEXT")),
            (self.sub_text, "字幕", sub_color),
            (str(self.res_count), "资源", theme.qc("TEXT")),
            (str(self.acc_count), "附属", theme.qc("TEXT")),
        )
        value_font = theme.ui_font(14, 600)
        label_font = theme.ui_font(10, 500, spacing=0.4)
        value_metrics = QFontMetrics(value_font)
        value_top = height - 80.0
        value_h = 20.0
        label_top = height - 58.0
        label_h = 14.0
        cell_w = iw / 4.0
        line_color = theme.qc("LINE")
        faint = theme.qc("FAINT")
        for index, (value, label, color) in enumerate(cells):
            cell_x = ix + cell_w * index
            if index > 0:
                painter.setPen(QPen(line_color, 1.0))
                painter.drawLine(
                    QPointF(cell_x, value_top + 3.0), QPointF(cell_x, label_top + label_h - 2.0)
                )
            offset = 0.0 if index == 0 else 10.0
            text_x = cell_x + offset
            text_w = max(12.0, cell_w - offset - 3.0)
            painter.setFont(value_font)
            painter.setPen(color)
            painter.drawText(
                QRectF(text_x, value_top, text_w, value_h),
                _ALIGN_LEFT,
                value_metrics.elidedText(value, Qt.TextElideMode.ElideRight, int(text_w)),
            )
            painter.setFont(label_font)
            painter.setPen(faint)
            painter.drawText(QRectF(text_x, label_top, text_w, label_h), _ALIGN_LEFT, label)

    def _paint_footer(self, painter: QPainter, ix: float, iw: float, height: float) -> None:
        separator_y = height - 35.0
        painter.setPen(QPen(theme.qc("LINE"), 1.0))
        painter.drawLine(QPointF(ix, separator_y), QPointF(ix + iw, separator_y))

        footer_top = height - 27.0
        footer_h = 15.0
        font = theme.ui_font(11, 400)
        metrics = QFontMetrics(font)
        size_w = metrics.horizontalAdvance(self.size_text)
        painter.setFont(font)
        painter.setPen(theme.qc("MUTED"))
        painter.drawText(
            QRectF(ix + iw - size_w - 2.0, footer_top, size_w + 2.0, footer_h), _ALIGN_RIGHT, self.size_text
        )

        if self.matched:
            dot_color = theme.qc("TEAL")
            text = f"Bangumi · {self.date}" if self.date else "Bangumi 已匹配"
            text_color = theme.qc("MUTED")
        else:
            dot_color = theme.qc("AMBER")
            text = "未匹配元数据 · 待拉取"
            text_color = theme.qc("AMBER")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot_color)
        painter.drawEllipse(QPointF(ix + 3.0, footer_top + footer_h / 2.0), 3.0, 3.0)

        text_x = ix + 12.0
        text_w = max(12.0, iw - 12.0 - size_w - 12.0)
        painter.setFont(font)
        painter.setPen(text_color)
        painter.drawText(
            QRectF(text_x, footer_top, text_w, footer_h),
            _ALIGN_LEFT,
            metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(text_w)),
        )


# ------------------------------------------------------------------ 卡片页


class _HistoryScrollArea(QScrollArea):
    """观看历史横向滚动区：鼠标滚轮 / 触控板纵向滑动映射为左右滚动。"""

    def handle_wheel(self, event) -> bool:
        """处理一次滚轮事件：有横向溢出时映射为左右滚动并返回 True。"""
        bar = self.horizontalScrollBar()
        if bar.maximum() <= 0:
            return False
        delta = event.angleDelta()
        dx = delta.x()
        dy = delta.y()
        if dx == 0 and dy == 0:
            pixel = event.pixelDelta()
            dx = pixel.x()
            dy = pixel.y()
        # 滚轮向下 / 触控板向下 → 向右浏览更早的历史；向上 → 向左。
        step = dx if dx != 0 else dy
        if step:
            bar.setValue(bar.value() - int(step))
        event.accept()
        return True

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self.handle_wheel(event):
            event.ignore()


class CardsPage(QWidget):
    """卡片列表页：顶部类型筛选 + 情报卡网格。"""

    work_activated = Signal(str)
    work_menu = Signal(str, object)
    work_selected = Signal(str)
    history_activated = Signal(str, str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        watch: watch_mod.WatchStore | None = None,
    ) -> None:
        super().__init__(parent)
        self._library: dict | None = None
        self._index_path: Path = library_mod.resolve_index_path(None)
        self._watch = watch if watch is not None else watch_mod.WatchStore()
        self._cards: list[WorkCard] = []
        self._history_chips: list[HistoryChip] = []
        self._empty: QLabel | None = None
        self._filter = "all"
        self._selected_id: str | None = None
        self._cols = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 14, 22, 18)
        layout.setSpacing(10)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.filter_bar = QFrame(self)
        self.filter_bar.setObjectName("cardsFilter")
        bar_layout = QHBoxLayout(self.filter_bar)
        bar_layout.setContentsMargins(3, 3, 3, 3)
        bar_layout.setSpacing(2)
        self._filter_buttons: dict[str, QPushButton] = {}
        for key, base in (
            ("all", "全部"),
            (library_mod.CATEGORY_TV, "番剧"),
            (library_mod.CATEGORY_MOVIE, "剧场版"),
        ):
            button = QPushButton(base, self.filter_bar)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("baseLabel", base)
            button.clicked.connect(lambda _checked=False, k=key: self.set_filter(k))
            bar_layout.addWidget(button)
            self._filter_buttons[key] = button
        self._filter_buttons["all"].setChecked(True)

        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("cardsSearch")
        self.search_edit.setPlaceholderText("搜索作品名 / 原名 / 文件名 / 字幕组…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(170)
        self.search_edit.setMaximumWidth(300)
        self.search_edit.setToolTip("按作品名、原名、AI 标题、文件名、字幕组等筛选仓库卡片")
        self.search_edit.textChanged.connect(self._on_search_changed)

        self.meta_label = QLabel("", self)
        self.meta_label.setProperty("role", "hint")
        filter_row.addWidget(self.filter_bar, 0)
        filter_row.addSpacing(8)
        filter_row.addWidget(self.search_edit, 0)
        filter_row.addStretch(1)
        filter_row.addWidget(self.meta_label, 0)
        layout.addLayout(filter_row)

        # 观看历史：横向滚动的最近观看作品（点击继续播放）
        self.history_bar = QFrame(self)
        self.history_bar.setObjectName("cardsHistory")
        self.history_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        history_bar_layout = QHBoxLayout(self.history_bar)
        history_bar_layout.setContentsMargins(12, 8, 10, 8)
        history_bar_layout.setSpacing(10)
        self.history_caption = QLabel("观看历史", self.history_bar)
        self.history_caption.setObjectName("historyCaption")
        self.history_hint = QLabel(
            "还没有观看记录：在作品详情点「立即播放」后会出现在这里", self.history_bar
        )
        self.history_hint.setObjectName("historyHint")
        self.history_scroll = _HistoryScrollArea(self.history_bar)
        self.history_scroll.setObjectName("historyScroll")
        self.history_scroll.setWidgetResizable(True)
        self.history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.history_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.history_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history_scroll.setFixedHeight(HistoryChip.HEIGHT + 2)
        self.history_scroll.horizontalScrollBar().rangeChanged.connect(
            self._on_history_range_changed
        )
        self.history_scroll.viewport().installEventFilter(self)
        self.history_scroll.installEventFilter(self)
        self.history_host = QWidget()
        self.history_host.setObjectName("historyHost")
        self.history_host.installEventFilter(self)
        self.history_layout = QHBoxLayout(self.history_host)
        self.history_layout.setContentsMargins(0, 0, 0, 0)
        self.history_layout.setSpacing(8)
        self.history_scroll.setWidget(self.history_host)
        history_bar_layout.addWidget(self.history_caption, 0)
        history_bar_layout.addWidget(self.history_scroll, 1)
        history_bar_layout.addWidget(self.history_hint, 0)
        layout.addWidget(self.history_bar)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.host = QWidget()
        self.host.setObjectName("cardsHost")
        self.host.setStyleSheet("QWidget#cardsHost { background: transparent; }")
        self.grid = QGridLayout(self.host)
        self.grid.setContentsMargins(0, 2, 8, 12)
        self.grid.setHorizontalSpacing(_GRID_GAP)
        self.grid.setVerticalSpacing(_GRID_GAP)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.host)
        layout.addWidget(self.scroll, 1)

        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        self._status_level = ""
        layout.addWidget(self.status)

        self.scroll.viewport().installEventFilter(self)
        self.refresh_theme()
        self.refresh_history()

    # -- 对外

    def set_library(self, library: dict | None, index_path: Path) -> None:
        self._library = library if isinstance(library, dict) else None
        self._index_path = index_path
        self._rebuild()
        self.refresh_history()

    def current_filter(self) -> str:
        return self._filter

    def set_filter(self, key: str) -> None:
        if key not in self._filter_buttons:
            key = "all"
        button = self._filter_buttons[key]
        if not button.isChecked():
            button.setChecked(True)
        if key == self._filter:
            return
        self._filter = key
        self._rebuild()
        self.scroll.verticalScrollBar().setValue(0)

    def _on_search_changed(self, *_args) -> None:
        if isinstance(self._library, dict):
            self._rebuild()
            self.scroll.verticalScrollBar().setValue(0)

    def refresh_history(self) -> None:
        """重建观看历史条（读取共享的 WatchStore 内存数据）。"""
        while self.history_layout.count():
            item = self.history_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._history_chips = []
        entries = self._watch.history()
        if not entries:
            self.history_scroll.hide()
            self.history_scroll.setFixedHeight(HistoryChip.HEIGHT + 2)
            if not getattr(self._watch, "save_history", True):
                self.history_hint.setText(
                    "已关闭「保存历史播放记录」，不会记录观看历史（可在 设置 → 播放器设置 中开启）"
                )
            else:
                self.history_hint.setText(
                    "还没有观看记录：在作品详情点「立即播放」后会出现在这里"
                )
            self.history_hint.show()
            return
        self.history_hint.hide()
        self.history_scroll.show()
        for entry in entries:
            chip = HistoryChip(entry, self.history_host)
            chip.installEventFilter(self)
            chip.clicked.connect(self.history_activated.emit)
            self.history_layout.addWidget(chip, 0)
            self._history_chips.append(chip)
        self.history_layout.addStretch(1)
        QTimer.singleShot(0, self._sync_history_height)

    def _on_history_range_changed(self, _minimum: int, maximum: int) -> None:
        self._sync_history_height(maximum)
        QTimer.singleShot(0, self._sync_history_height)

    def _sync_history_height(self, maximum: int | None = None) -> None:
        """有横向溢出时给滚动条单独留出高度，避免压住历史卡片底部进度条。"""
        scroll = self.history_scroll
        if maximum is None:
            maximum = scroll.horizontalScrollBar().maximum()
        extra = 0
        if maximum > 0:
            bar = scroll.horizontalScrollBar()
            extra = max(8, bar.sizeHint().height())
        target = HistoryChip.HEIGHT + 2 + extra
        if scroll.minimumHeight() != target or scroll.maximumHeight() != target:
            scroll.setFixedHeight(target)

    def history_count(self) -> int:
        return len(self._history_chips)

    def select(self, work_id: str | None) -> None:
        self._selected_id = work_id
        for card in self._cards:
            card.set_selected(card.work_id == work_id)

    def ensure_visible(self, work_id: str) -> None:
        """把对应卡片滚到可视区（切换季度时同步仓库列表选中项）。"""
        for card in self._cards:
            if card.work_id == work_id:
                self.scroll.ensureWidgetVisible(card, 0, 24)
                break

    def _on_card_clicked(self, work_id: str) -> None:
        """每次单击都发 work_selected（重复点同一张卡也会触发）。"""
        self.select(work_id)
        self.work_selected.emit(work_id)

    def card_count(self) -> int:
        return len(self._cards)

    def column_count(self) -> int:
        return self._cols

    def refresh_theme(self) -> None:
        self._apply_filter_style()
        self._apply_status_style()
        for card in self._cards:
            card.update()
        for chip in self._history_chips:
            chip.update()

    def set_status(self, text: str, level: str = "") -> None:
        self._status_level = level
        self.status.setText(text)
        self._apply_status_style()

    def _apply_status_style(self) -> None:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        self.status.setStyleSheet(
            f"color: {colors.get(self._status_level, theme.MUTED_INK)};"
        )

    # -- 内部

    def _apply_filter_style(self) -> None:
        self.filter_bar.setStyleSheet(
            f"""
QFrame#cardsFilter {{
    background: {theme.PANEL_2};
    border: 1px solid {theme.LINE};
    border-radius: 10px;
}}
QPushButton {{
    min-height: 30px; max-height: 30px; padding: 0 14px; border-radius: 7px;
    border: 1px solid transparent; background: transparent; color: {theme.MUTED};
    font-size: 12px; font-weight: 600;
}}
QPushButton:hover {{
    color: {theme.TEXT}; background: transparent; border-color: transparent;
}}
QPushButton:checked {{
    background: {theme.FILTER_ON_BG}; color: {theme.FILTER_ON_TEXT};
    border: 1px solid {theme.FILTER_ON_BORDER};
}}
QPushButton:checked:hover {{
    background: {theme.FILTER_ON_BG}; border-color: {theme.FILTER_ON_BORDER};
}}
QPushButton:disabled {{
    color: {theme.BTN_DISABLED_TEXT}; background: transparent; border-color: transparent;
}}
"""
        )
        self.meta_label.style().unpolish(self.meta_label)
        self.meta_label.style().polish(self.meta_label)
        self.history_bar.setStyleSheet(
            f"""
QFrame#cardsHistory {{
    background: {theme.PANEL_2};
    border: 1px solid {theme.LINE};
    border-radius: 10px;
}}
QLabel#historyCaption {{
    color: {theme.TEXT_2}; font-size: 12px; font-weight: 600; background: transparent;
}}
QLabel#historyHint {{
    color: {theme.MUTED}; font-size: 11.5px; background: transparent;
}}
QScrollArea#historyScroll {{
    background: transparent; border: none;
}}
QScrollArea#historyScroll QWidget#qt_scrollarea_viewport {{
    background: transparent;
}}
QWidget#historyHost {{ background: transparent; }}
"""
        )

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.Wheel:
            history_scroll = getattr(self, "history_scroll", None)
            if history_scroll is not None and (
                watched is history_scroll
                or watched is history_scroll.viewport()
                or watched is getattr(self, "history_host", None)
                or isinstance(watched, HistoryChip)
            ):
                if history_scroll.handle_wheel(event):
                    return True
        elif etype == QEvent.Type.Resize:
            scroll = getattr(self, "scroll", None)
            if scroll is not None and watched is scroll.viewport():
                self._relayout()
        return super().eventFilter(watched, event)

    def _columns(self) -> int:
        width = self.scroll.viewport().width()
        if width <= 0:
            width = max(self.width() - 44, 0)
        return 2 if width >= _TWO_COLUMN_MIN else 1

    def _clear(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._cards = []
        self._empty = None
        self._cols = 0

    def _rebuild(self) -> None:
        works = []
        if isinstance(self._library, dict):
            works = [w for w in self._library.get("works", []) if isinstance(w, dict)]
        counts = {"all": len(works), library_mod.CATEGORY_TV: 0, library_mod.CATEGORY_MOVIE: 0}
        for work in works:
            category = work.get("category")
            if category in counts:
                counts[category] += 1
        has_library = isinstance(self._library, dict)
        for key, button in self._filter_buttons.items():
            base = button.property("baseLabel") or ""
            button.setText(f"{base} {counts.get(key, 0)}")
            button.setEnabled(has_library)

        query = self.search_edit.text().strip()
        key = self._filter if self._filter in self._filter_buttons else "all"
        filtered = (
            library_mod.search_works(self._library, query, category=key)
            if has_library
            else []
        )
        if has_library:
            matched = sum(
                1
                for work in works
                if isinstance(work.get("metadata"), dict) and work["metadata"].get("id")
            )
            covers = sum(
                1 for work in works if library_mod.cover_path(self._index_path, work.get("metadata"))
            )
            summary = f"已匹配元数据 {matched} / {len(works)} · 封面缓存 {covers}"
            if query:
                summary = f"匹配 {len(filtered)} / {len(works)} · {summary}"
            self.meta_label.setText(summary)
        else:
            self.meta_label.setText("")

        self._clear()
        if not has_library:
            self._show_empty(
                "还没有索引：请先到左侧「动漫管理」页扫描并构建，作品卡片会出现在这里。"
            )
        elif not filtered:
            if query:
                self._show_empty(f"没有找到匹配「{query}」的作品，换个关键词试试。")
            else:
                self._show_empty("这个分类下还没有作品。")
        else:
            for work in filtered:
                card = WorkCard(work, self._index_path, self.host)
                card.clicked.connect(self._on_card_clicked)
                card.activated.connect(self.work_activated.emit)
                card.menu_requested.connect(self.work_menu.emit)
                card.set_selected(card.work_id == self._selected_id)
                self._cards.append(card)
        self._relayout(force=True)

    def _show_empty(self, text: str) -> None:
        label = QLabel(text, self.host)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setWordWrap(True)
        label.setProperty("role", "hint")
        label.setMinimumHeight(180)
        self._empty = label

    def _relayout(self, force: bool = False) -> None:
        cols = self._columns()
        if not force and cols == self._cols and self.grid.count() > 0:
            return
        self._cols = cols
        while self.grid.count():
            self.grid.takeAt(0)
        for column in range(4):
            self.grid.setColumnStretch(column, 1 if column < cols else 0)
        if self._empty is not None:
            self.grid.addWidget(self._empty, 0, 0, 1, cols)
            self._empty.show()
            return
        for index, card in enumerate(self._cards):
            self.grid.addWidget(card, index // cols, index % cols)
            card.show()


# ------------------------------------------------------------------ 动漫仓库独立页


class WarehouseView(QWidget):
    """独立工具页「动漫仓库」：读取已构建的索引，以情报卡浏览全部作品。"""

    open_in_library = Signal(str)
    work_selected = Signal(str)
    metadata_changed = Signal(str)
    history_activated = Signal(str, str)

    def __init__(
        self,
        console,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
        *,
        watch: watch_mod.WatchStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.console = console
        self.cfg = cfg
        self._watch = watch if watch is not None else watch_mod.WatchStore()
        self._library: dict | None = None
        self._work_by_id: dict[str, dict] = {}
        self._index_path: Path = library_mod.resolve_index_path(cfg.library_index_path)

        self.cards = CardsPage(self, watch=self._watch)
        self.cards.work_activated.connect(self._on_work_activated)
        self.cards.work_menu.connect(self._on_card_menu)
        self.cards.work_selected.connect(self._on_card_selected)
        self.cards.history_activated.connect(self.history_activated.emit)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.cards)

    # -- 对外

    def refresh_settings(self) -> None:
        """进入页面时重新读取索引路径并加载最新索引。"""
        self._index_path = library_mod.resolve_index_path(self.cfg.library_index_path)
        self._install(library_mod.load_index(self.cfg.library_index_path))
        self.cards.refresh_history()

    def refresh_history(self) -> None:
        self.cards.refresh_history()

    def refresh_theme(self) -> None:
        self.cards.refresh_theme()

    # -- 对外查询 / 动作（详情面板与主窗口调用）

    def work(self, work_id: str) -> dict | None:
        return self._work_by_id.get(work_id)

    def select_work(self, work_id: str) -> None:
        """同步选中某张卡片并滚到可见（详情页切换季度时用）。"""
        if work_id not in self._work_by_id:
            return
        self.cards.select(work_id)
        self.cards.ensure_visible(work_id)

    def library(self) -> dict | None:
        return self._library

    def index_path(self) -> Path:
        return self._index_path

    def edit_metadata(self, work_id: str) -> None:
        work = self._work_by_id.get(work_id)
        if work is not None:
            self._open_meta_dialog_for(work)

    def refresh_work(self, work_id: str) -> dict | None:
        """重扫索引里的某部作品并写回索引（补齐字幕后刷新资源清单 / 卡片 / 详情）。"""
        if not isinstance(self._library, dict):
            return None
        try:
            work = library_mod.refresh_work(self._library, work_id)
        except OSError as exc:
            self.cards.set_status(f"刷新作品失败：{exc}", "error")
            self.console.write(f"刷新作品失败：{exc}", "error")
            return None
        if work is None:
            message = "刷新作品失败：作品或目录已不存在"
            self.cards.set_status(message, "warn")
            self.console.write(message, "warn")
            return None
        try:
            saved = library_mod.save_index(self._library, self.cfg.library_index_path)
        except OSError as exc:
            self.cards.set_status(f"保存索引失败：{exc}", "error")
            self.console.write(f"保存索引失败：{exc}", "error")
            return None
        self._index_path = Path(saved)
        self._install(self._library)
        self.cards.set_status(
            f"已重扫作品并写回索引：{work.get('title', '')}（{saved}）", "ok"
        )
        return work

    # -- 内部

    def _install(self, library: dict | None) -> None:
        self._library = library if isinstance(library, dict) else None
        self._work_by_id = {}
        if self._library is not None:
            for work in self._library.get("works", []):
                if isinstance(work, dict) and work.get("id"):
                    self._work_by_id[work["id"]] = work
        self.cards.set_library(self._library, self._index_path)

    def _selected_work(self, work_id: str) -> dict | None:
        return self._work_by_id.get(work_id)

    def _on_work_activated(self, work_id: str) -> None:
        if work_id in self._work_by_id:
            self.open_in_library.emit(work_id)

    def _on_card_selected(self, work_id: str) -> None:
        if work_id in self._work_by_id:
            self.work_selected.emit(work_id)

    def _on_card_menu(self, work_id: str, global_pos) -> None:
        work = self._selected_work(work_id)
        if work is None or not isinstance(self._library, dict):
            return
        self.cards.select(work_id)
        self.work_selected.emit(work_id)
        menu = QMenu(self)
        detail_action = menu.addAction("查看资源明细（动漫管理页）")
        open_action = menu.addAction("打开所在目录")
        menu.addSeparator()
        meta_action = menu.addAction("编辑元数据…")
        chosen = menu.exec(global_pos)
        if chosen is detail_action:
            self.open_in_library.emit(work_id)
        elif chosen is open_action:
            self.open_path(str(work.get("path", "")))
        elif chosen is meta_action:
            self._open_meta_dialog_for(work)

    def _open_meta_dialog_for(self, work: dict) -> None:
        if not isinstance(self._library, dict):
            return
        from .library_view import MetadataDialog

        dialog = MetadataDialog(work, self._library, self._index_path, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.changed:
            return
        try:
            saved = library_mod.save_index(self._library, self.cfg.library_index_path)
        except OSError as exc:
            self.cards.set_status(f"保存索引失败：{exc}", "error")
            self.console.write(f"保存索引失败：{exc}", "error")
            return
        self._index_path = Path(saved)
        self._install(self._library)
        message = dialog.result_message or "元数据已更新"
        self.cards.set_status(message, "ok")
        self.console.write(message, "ok")
        self.metadata_changed.emit(str(work.get("id") or ""))

    def open_path(self, path: str) -> None:
        target = Path(path)
        if not target.exists():
            self.cards.set_status(f"路径不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
