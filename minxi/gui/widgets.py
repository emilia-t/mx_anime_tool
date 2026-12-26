"""夜航 · 剪辑台的公共控件：顶栏、图标导航轨、主题开关、指标条、运行步骤面板等。

这些部件只负责呈现与发信号，不碰业务；业务状态仍由各页面（如 RenameView）持有。
颜色全部经 ``theme`` 令牌读取，切换白天 / 黑夜后各自的 ``refresh_theme()`` 会重绘。
"""

from __future__ import annotations

import html
import math
from typing import Iterable

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QSplitterHandle,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, app as app_mod
from . import theme
from .player_tabs import PlayerTabsBar

# ------------------------------------------------------------------ 图标（24×24 线性图标，取自草稿）
NAV_ICON_BODIES: dict[str, str] = {
    "rename": (
        '<path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/><path d="M13.5 7.5l3 3"/>'
    ),
    "ainame": (
        '<path d="M11 3l1.7 4.8L17.5 9.5l-4.8 1.7L11 16l-1.7-4.8L4.5 9.5l4.8-1.7L11 3Z"/>'
        '<path d="M18.5 14.5l.9 2.4 2.4.9-2.4.9-.9 2.4-.9-2.4-2.4-.9 2.4-.9.9-2.4Z"/>'
    ),
    "split": (
        '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M12 4.5v15"/>'
        '<path d="M7 9h2M7 12h2M15 12h2M15 15h2"/>'
    ),
    "subcheck": (
        '<rect x="3" y="5" width="18" height="14" rx="2"/>'
        '<path d="M7 14.5h4M13 9.5h4M13 13h4M7 10h1"/>'
    ),
    # MKV 内嵌字幕提取：字幕方框 + 向下导出箭头
    "subextract": (
        '<rect x="3" y="4" width="18" height="12.5" rx="2"/>'
        '<path d="M7 8h5M7 11h3"/><path d="M12 16.5v4M9.4 18.1L12 20.7l2.6-2.6"/>'
    ),
    "anime": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 20h14"/>',
    # 动漫管理：A · 片单 · 卡叠（片单板 + 顶部夹 + 对勾 / 余线）
    "library": (
        '<path d="M9 4.6H7.2A2.2 2.2 0 0 0 5 6.8v10.8a2.2 2.2 0 0 0 2.2 2.2h9.6'
        'a2.2 2.2 0 0 0 2.2-2.2V6.8a2.2 2.2 0 0 0-2.2-2.2H15"/>'
        '<rect x="9" y="2.8" width="6" height="3.6" rx="1.2"/>'
        '<path d="M8.8 12l1.9 1.9 3.5-3.8"/>'
        '<path d="M8.8 16.9h6.4"/>'
    ),
    # 动漫仓库：D · 场记 · 星卡（5:7 海报卡 + 描边五角星 + 片名线）
    "warehouse": (
        '<rect x="4.6" y="3" width="14.8" height="18" rx="2.4"/>'
        '<path d="M12 7L12.91 9.35L15.42 9.49L13.47 11.08L14.12 13.51'
        'L12 12.15L9.88 13.51L10.53 11.08L8.58 9.49L11.09 9.35Z"/>'
        '<path d="M8.6 18.2h6.8"/>'
    ),
    # 书签管理：丝带书签 + 顶部圆孔
    "bookmarks": (
        '<path d="M6.5 3.5h11a1.5 1.5 0 0 1 1.5 1.5v15.5l-7-4.2-7 4.2V5a1.5 1.5 0 0 1 1.5-1.5Z"/>'
        '<circle cx="12" cy="9.4" r="1.4"/>'
    ),
    # 齿轮（不用太阳光芒，免得和左下角主题开关的太阳图标混淆）
    "settings": (
        '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0'
        'l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51'
        'a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08'
        'a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18'
        'a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39'
        'a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09'
        'a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25'
        'a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>'
    ),
}

# 导航轨里每个工具的小标签
NAV_LABELS: dict[str, str] = {
    "rename": "重命名",
    "ainame": "AI 改名",
    "split": "字幕拆分",
    "subcheck": "字幕检查",
    "subextract": "字幕提取",
    "anime": "番剧下载",
    "library": "动漫管理",
    "warehouse": "动漫仓库",
    "bookmarks": "书签管理",
    "settings": "设置",
}

_SVG_CACHE: dict[tuple[str, str], QSvgRenderer] = {}


def nav_renderer(key: str, color: str) -> QSvgRenderer:
    cache_key = (key, color)
    renderer = _SVG_CACHE.get(cache_key)
    if renderer is None:
        body = NAV_ICON_BODIES.get(key, "")
        markup = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round">{body}</svg>'
        )
        renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
        _SVG_CACHE[cache_key] = renderer
    return renderer


# ------------------------------------------------------------------ 小工具


def set_variant(button: QPushButton, variant: str) -> None:
    """给按钮设置样式变体：primary / soft / ghost / danger / dangerSolid / filter。"""
    button.setProperty("variant", variant)
    button.style().unpolish(button)
    button.style().polish(button)


def legend_chip(color: str, text: str) -> QLabel:
    label = QLabel(
        f"<span style='color:{color}; font-size:11px'>●</span>&nbsp;{html.escape(text)}"
    )
    label.setObjectName("legendChip")
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
    return label


def page_header(title: str, lede: str = "", *, dialog: bool = False) -> QWidget:
    """页面抬头：25px 标题 + 一句说明（对话框用 20px）。"""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 4)
    layout.setSpacing(5)
    label = QLabel(title)
    label.setProperty("role", "dialogTitle" if dialog else "title")
    layout.addWidget(label)
    if lede:
        sub = QLabel(lede)
        sub.setProperty("role", "lede")
        sub.setWordWrap(True)
        layout.addWidget(sub)
    return box


def make_hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    return label


# ------------------------------------------------------------------ 顶栏


class TopBar(QWidget):
    """48px 顶栏：标志 + 字标 + 面包屑 + 内核状态 + 版本药丸。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(48)
        self._index = "01"
        self._title = "字幕文件批量重命名"

        logo = QLabel("m", self)
        logo.setObjectName("logoBadge")
        logo.setFixedSize(24, 24)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.wordmark = QLabel(self)
        self.wordmark.setObjectName("wordmark")
        self.wordmark.setTextFormat(Qt.TextFormat.RichText)

        self.divider = QFrame(self)
        self.divider.setFixedSize(1, 16)

        self.crumb = QLabel(self)
        self.crumb.setObjectName("crumb")
        self.crumb.setTextFormat(Qt.TextFormat.RichText)

        self.kernel = QLabel(self)
        self.kernel.setObjectName("kernelState")
        self.kernel.setTextFormat(Qt.TextFormat.RichText)

        self.version = QLabel(f"v{__version__}", self)
        self.version.setObjectName("verPill")

        # 顶部播放标签页：多个播放页面在这里切换（没有播放页时不画任何东西）
        self.tabs = PlayerTabsBar(self)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        layout.setSpacing(10)
        layout.addWidget(logo)
        layout.addWidget(self.wordmark)
        layout.addSpacing(4)
        layout.addWidget(self.divider)
        layout.addSpacing(4)
        layout.addWidget(self.crumb)
        layout.addSpacing(8)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.kernel)
        layout.addWidget(self.version)

        self.refresh_theme()
        self.set_crumb(self._index, self._title)

    def refresh_theme(self) -> None:
        self.wordmark.setText(
            "mx_anime<span style='font-weight:400; color:"
            f"{theme.WORDMARK_SUB}'>_tool</span>"
        )
        self.kernel.setText(
            f"<span style='color:{theme.TEAL}'>●</span>&nbsp; 内核就绪"
        )
        self.divider.setStyleSheet(f"background: {theme.LINE_2}; border: none;")
        self.tabs.refresh_theme()
        self.set_crumb(self._index, self._title)

    def set_crumb(self, index: str, title: str) -> None:
        self._index = index
        self._title = title
        prefix = f"{html.escape(index)} " if index else ""
        self.crumb.setText(
            "本地工作台&nbsp;&nbsp;/&nbsp;&nbsp;"
            f"<span style='color:{theme.CRUMB_CURRENT}; font-weight:500'>"
            f"{prefix}{html.escape(title)}</span>"
        )


# ------------------------------------------------------------------ 主题开关


class ThemeSwitch(QAbstractButton):
    """左下角的白天 / 黑夜开关：胶囊轨道 + 滑钮（月亮 / 太阳）+ 当前模式小字。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("themeSwitch")
        self.setCheckable(True)
        self.setFixedSize(60, 46)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName("白天 / 黑夜模式开关")
        self.setAccessibleDescription("切换界面为黑夜模式或白天模式")
        self._hover = False
        self._pos = 0.0  # 0 = 黑夜（滑钮在左），1 = 白天（滑钮在右）
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._on_toggled)
        self._sync_tooltip()

    # ---- 状态同步 ----
    def sync_state(self, light: bool) -> None:
        """只同步显示状态，不触发切换信号、不播动画。"""
        self.blockSignals(True)
        self.setChecked(light)
        self.blockSignals(False)
        self._anim.stop()
        self._pos = 1.0 if light else 0.0
        self._sync_tooltip()
        self.update()

    def _on_anim(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()
        self._sync_tooltip()

    def _sync_tooltip(self) -> None:
        if self.isChecked():
            self.setToolTip("当前：白天模式 · 点击切换到黑夜模式")
        else:
            self.setToolTip("当前：黑夜模式 · 点击切换到白天模式")

    # ---- 交互反馈 ----
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self.update()
        super().leaveEvent(event)

    # ---- 绘制 ----
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = float(self.width())
        height = float(self.height())
        if self._hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qc("SWITCH_HOVER_BG"))
            painter.drawRoundedRect(QRectF(0.0, 1.0, width, height - 2.0), 8.0, 8.0)

        checked = self.isChecked()
        track_x, track_y, track_w, track_h = 8.0, 5.0, 44.0, 24.0
        fill = theme.qc("SWITCH_ON_BG") if checked else theme.qc("SWITCH_TRACK_OFF")
        border = theme.qc("SWITCH_ON_BORDER") if checked else theme.qc("SWITCH_TRACK_BORDER")
        painter.setBrush(fill)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(
            QRectF(track_x + 0.5, track_y + 0.5, track_w - 1.0, track_h - 1.0),
            (track_h - 1.0) / 2.0,
            (track_h - 1.0) / 2.0,
        )

        knob_d = 18.0
        knob_y = track_y + (track_h - knob_d) / 2.0
        left_x = track_x + 3.0
        right_x = track_x + track_w - 3.0 - knob_d
        knob_x = left_x + (right_x - left_x) * self._pos

        painter.setBrush(theme.qc("SWITCH_KNOB"))
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            painter.setPen(QPen(theme.qc("SWITCH_KNOB_BORDER"), 1.0))
        painter.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        icon = QRectF(knob_x + 3.3, knob_y + 3.3, 11.4, 11.4)
        if checked:
            self._draw_sun(painter, icon, theme.qc("SWITCH_ICON_SUN"))
        else:
            self._draw_moon(painter, icon, theme.qc("SWITCH_ICON_MOON"))

        font = theme.ui_font(10, 600)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.2)
        painter.setFont(font)
        painter.setPen(theme.qc("SWITCH_CAPTION"))
        painter.drawText(
            QRectF(0.0, 33.0, width, 13.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            "白天模式" if checked else "黑夜模式",
        )
        painter.end()

    @staticmethod
    def _draw_sun(painter: QPainter, rect: QRectF, color: QColor) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center = rect.center()
        radius = rect.width() * 0.21
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)
        pen = QPen(color, 1.35)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        inner = radius + 1.5
        outer = rect.width() / 2.0 - 0.3
        for index in range(8):
            angle = math.radians(index * 45.0)
            cos_a, sin_a = math.cos(angle), math.sin(angle)
            painter.drawLine(
                QPointF(center.x() + cos_a * inner, center.y() + sin_a * inner),
                QPointF(center.x() + cos_a * outer, center.y() + sin_a * outer),
            )
        painter.restore()

    @staticmethod
    def _draw_moon(painter: QPainter, rect: QRectF, color: QColor) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QPainterPath()
        outer.addEllipse(rect.adjusted(0.6, 0.4, -0.8, -0.4))
        cut = QPainterPath()
        cut.addEllipse(rect.translated(rect.width() * 0.42, -rect.height() * 0.30))
        crescent = outer.subtracted(cut)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(crescent)
        painter.restore()


# ------------------------------------------------------------------ 菜单展开按钮


class RailToggle(QAbstractButton):
    """图标轨顶部的展开 / 收起按钮：胶囊描边 + 旋转箭头 + 行动文案。

    收起时只显示箭头；展开过程中箭头随进度旋转 180°，宽度拉开后淡入文案。
    """

    COLLAPSED_W = 48
    HEIGHT = 30

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("railToggle")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("展开 / 收起左侧菜单")
        self.setToolTip("展开菜单，显示完整功能名称")
        self._hover = False
        self._pressed = False
        self._progress = 0.0

    def set_progress(self, value: float) -> None:
        self._progress = max(0.0, min(1.0, float(value)))
        self.setToolTip(
            "收起菜单，只保留图标与简称"
            if self._progress > 0.001
            else "展开菜单，显示完整功能名称"
        )
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = float(self.width())
        height = float(self.height())
        p = self._progress
        active = self._hover or self._pressed

        rect = QRectF(0.6, 0.6, width - 1.2, height - 1.2)
        radius = (height - 1.2) / 2.0
        painter.setPen(QPen(QColor(theme.TEAL) if active else theme.qc("LINE_2"), 1.0))
        painter.setBrush(
            theme.qc("RAIL_ACTIVE_BG") if active else theme.qc("RAIL_HOVER_BG")
        )
        painter.drawRoundedRect(rect, radius, radius)

        ink = QColor(theme.TEAL) if active else theme.qc("RAIL_HOVER_INK")
        label = "收起菜单" if p > 0.001 else "展开菜单"
        alpha = max(0.0, min(1.0, (width - 76.0) / 56.0))
        text_w = 0.0
        if alpha > 0.02:
            font = theme.ui_font(11, 500)
            painter.setFont(font)
            text_w = float(painter.fontMetrics().horizontalAdvance(label))
        gap = 6.0 if alpha > 0.02 else 0.0
        total = 10.0 + gap + text_w
        start_x = (width - total) / 2.0
        center_x = start_x + 5.0
        center_y = height / 2.0

        # 箭头：收起朝右，随进度旋转到朝左
        angle = math.pi * p
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        points = []
        for px, py in ((-2.2, -4.6), (2.4, 0.0), (-2.2, 4.6)):
            points.append(
                QPointF(
                    center_x + px * cos_a - py * sin_a,
                    center_y + px * sin_a + py * cos_a,
                )
            )
        pen = QPen(ink, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(points)

        if alpha > 0.02:
            painter.save()
            painter.setOpacity(alpha)
            painter.setFont(theme.ui_font(11, 500))
            painter.setPen(ink)
            painter.drawText(
                QRectF(start_x + 16.0, 0.0, text_w + 2.0, height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            painter.restore()
        painter.end()


# ------------------------------------------------------------------ 滚轮防护输入部件


class NoWheelComboBox(QComboBox):
    """不随鼠标滚轮切换选项的下拉框。

    滚轮事件直接忽略，交给外层滚动区滚动页面，避免滚动设置页时误改选项；
    点击展开的弹出列表仍可用滚轮浏览，键盘上下键也照常切换。
    """

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.ignore()


class NoWheelSpinBox(QSpinBox):
    """不随鼠标滚轮增减数值的数值输入框（键盘输入、上下箭头与按钮不受影响）。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.ignore()


# ------------------------------------------------------------------ 图标导航轨


class IconRail(QWidget):
    """76px 图标轨：每个工具一个 60×58 的图标 + 短标签，选中项青绿竖条。

    最下方（左下角）固定放主题开关，设置等系统入口始终固定在底部、始终可点。
    顶部展开按钮把轨道从 76px 动画展开到 ``EXPANDED_WIDTH``（248px），展开后每项
    显示完整功能名称与一句简述；再点收起回到图标 + 简称。
    主工具列表放在「展开按钮下方 ~ 底部设置按钮上方」的视口里：内容高度超过视口
    （即菜单按钮高过设置区上沿）时不压扁、不重叠，而是在右侧显示竖向滚动条，
    支持鼠标滚轮、拖动滑块和点击轨道滚动。
    """

    chosen = Signal(str)

    WIDTH = 76
    EXPANDED_WIDTH = 248
    ITEM_W = 60
    ITEM_H = 58
    ITEM_X = 8
    ITEM_GAP = 4
    TOP_PAD = 10
    TOGGLE_TOP = 10
    TOGGLE_GAP = 8
    BOTTOM_PAD = 68  # 12 底边距 + 46 开关 + 10 间隔
    NORMAL_GAP = 8  # 主工具视口与底部设置区之间的留白
    COMPACT_TOP = 6
    COMPACT_BOTTOM = 6
    COMPACT_LABEL_MIN_H = 44.0
    EXPAND_MS = 220
    # 主工具视口至少留出这么高才保留顶部展开按钮；再矮就先藏起展开按钮腾空间
    MIN_TOGGLE_VIEW_H = 100.0
    SCROLL_W = 4.0
    SCROLL_RIGHT = 2.0
    SCROLL_HIT_W = 8.0
    SCROLL_MIN_THUMB = 26.0
    SCROLL_STEP = 66.0  # 一格滚轮约滚动一项
    SCROLL_MS = 150

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("rail")
        self.setFixedWidth(self.WIDTH)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._main: list[tuple[str, str]] = []
        for spec in app_mod.TOOLS:
            if spec.ready and spec.key in NAV_ICON_BODIES:
                self._main.append((spec.key, spec.name))
        self._bottom: list[tuple[str, str]] = []
        for spec in app_mod.SYSTEM_TOOLS:
            if spec.ready and spec.key in NAV_ICON_BODIES:
                self._bottom.append((spec.key, spec.name))

        self._active = self._main[0][0] if self._main else ""
        self._hover: str | None = None
        self._tips: dict[str, str] = {
            spec.key: spec.summary for spec in (*app_mod.TOOLS, *app_mod.SYSTEM_TOOLS)
        }
        self._full_names: dict[str, tuple[str, str]] = {
            spec.key: (spec.name, spec.summary)
            for spec in (*app_mod.TOOLS, *app_mod.SYSTEM_TOOLS)
        }

        # 主工具区滚动：_scroll 当前像素偏移，_scroll_goal 目标（滚轮动画用）
        self._scroll = 0.0
        self._scroll_goal = 0.0
        self._scroll_anim = QVariantAnimation(self)
        self._scroll_anim.setDuration(self.SCROLL_MS)
        self._scroll_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._scroll_anim.valueChanged.connect(self._apply_scroll)
        self._hover_scroll = False
        self._dragging_scroll = False
        self._drag_offset = 0.0
        self._drag_info: tuple[float, float, float] | None = None

        # 展开状态：_progress 0 = 收起（76px），1 = 展开（248px）
        self._expanded = False
        self._progress = 0.0
        self._exp_anim = QVariantAnimation(self)
        self._exp_anim.setDuration(self.EXPAND_MS)
        self._exp_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._exp_anim.valueChanged.connect(self._on_expand_value)

        self.toggle = RailToggle(self)
        self.toggle.clicked.connect(self.toggle_expanded)

        self.theme_switch = ThemeSwitch(self)
        self.theme_switch.move((self.WIDTH - self.theme_switch.width()) // 2, 0)
        self._layout_children()

    # ---- 坐标 ----
    def _content_h(self) -> float:
        count = len(self._main)
        if count <= 0:
            return 0.0
        return float(count * self.ITEM_H + (count - 1) * self.ITEM_GAP)

    def _bottom_top(self) -> float:
        """底部系统区第一项（设置）的上沿。"""
        count = len(self._bottom)
        if count <= 0:
            return float(self.height()) - self.BOTTOM_PAD + self.ITEM_GAP
        return (
            float(self.height())
            - self.BOTTOM_PAD
            - count * (self.ITEM_H + self.ITEM_GAP)
            + self.ITEM_GAP
        )

    def _toggle_visible(self) -> bool:
        top_with_toggle = self.TOP_PAD + RailToggle.HEIGHT + self.TOGGLE_GAP
        return (self._bottom_top() - self.NORMAL_GAP - top_with_toggle) >= self.MIN_TOGGLE_VIEW_H

    def _viewport_top(self) -> float:
        if self._toggle_visible():
            return float(self.TOP_PAD + RailToggle.HEIGHT + self.TOGGLE_GAP)
        return float(self.COMPACT_TOP)

    def _viewport_h(self) -> float:
        limit = self._bottom_top() - self.NORMAL_GAP
        return max(0.0, limit - self._viewport_top())

    def _viewport_bottom(self) -> float:
        return self._viewport_top() + self._viewport_h()

    def _max_scroll(self) -> float:
        return max(0.0, self._content_h() - self._viewport_h())

    def _has_scrollbar(self) -> bool:
        return self._max_scroll() > 0.5

    def _normal_min_h(self) -> float:
        """主工具刚好放满视口、无需滚动条的最小高度（含展开按钮与底部设置）。"""
        top_h = self.TOP_PAD + RailToggle.HEIGHT + self.TOGGLE_GAP
        bottom_h = (
            self.BOTTOM_PAD
            + len(self._bottom) * (self.ITEM_H + self.ITEM_GAP)
            - self.ITEM_GAP
        )
        return float(top_h + self._content_h() + self.NORMAL_GAP + bottom_h)

    def _item_w(self) -> float:
        reserve = (self.SCROLL_RIGHT + self.SCROLL_W + 4.0) if self._has_scrollbar() else 0.0
        full = max(float(self.ITEM_W), float(self.width()) - 2.0 * self.ITEM_X - reserve)
        return float(self.ITEM_W) + (full - float(self.ITEM_W)) * self._progress

    def _main_rect(self, index: int) -> QRectF:
        y = self._viewport_top() + index * (self.ITEM_H + self.ITEM_GAP) - self._scroll
        return QRectF(self.ITEM_X, y, self._item_w(), self.ITEM_H)

    def _bottom_rect(self, index: int) -> QRectF:
        count = len(self._bottom)
        y = self.height() - self.BOTTOM_PAD - (count - index) * (self.ITEM_H + self.ITEM_GAP) + self.ITEM_GAP
        return QRectF(self.ITEM_X, y, self._item_w(), self.ITEM_H)

    def _entries(self):
        for index, (key, _name) in enumerate(self._main):
            yield key, self._main_rect(index)
        for index, (key, _name) in enumerate(self._bottom):
            yield key, self._bottom_rect(index)

    def _compact(self) -> bool:
        return not self._toggle_visible()

    def _can_expand(self) -> bool:
        return self._toggle_visible()

    def _key_at(self, pos: QPointF) -> str | None:
        for index, (key, _name) in enumerate(self._bottom):
            if self._bottom_rect(index).contains(pos):
                return key
        top = self._viewport_top()
        if not (top <= pos.y() < top + self._viewport_h()):
            return None
        for index, (key, _name) in enumerate(self._main):
            if self._main_rect(index).contains(pos):
                return key
        return None

    # ---- 滚动条 ----
    def _scrollbar_track(self) -> QRectF | None:
        if not self._has_scrollbar():
            return None
        x = float(self.width()) - self.SCROLL_RIGHT - self.SCROLL_W
        return QRectF(x, self._viewport_top(), self.SCROLL_W, self._viewport_h())

    def _scrollbar_thumb(self) -> QRectF | None:
        view_h = self._viewport_h()
        content = self._content_h()
        if view_h <= 0.0 or content <= view_h + 0.5:
            return None
        thumb_h = max(self.SCROLL_MIN_THUMB, min(view_h, view_h * view_h / content))
        max_s = content - view_h
        ratio = self._scroll / max_s if max_s > 0 else 0.0
        top = self._viewport_top() + ratio * (view_h - thumb_h)
        x = float(self.width()) - self.SCROLL_RIGHT - self.SCROLL_W
        return QRectF(x, top, self.SCROLL_W, thumb_h)

    def _in_scroll_zone(self, pos: QPointF) -> bool:
        if not self._has_scrollbar():
            return False
        return (
            pos.x() >= float(self.width()) - self.SCROLL_HIT_W
            and self._viewport_top() <= pos.y() <= self._viewport_bottom()
        )

    def scroll_value(self) -> float:
        return self._scroll

    def scroll_bar_rect(self) -> QRectF | None:
        """当前滑块矩形（供自检 / 自动化使用）。"""
        return self._scrollbar_thumb()

    def _apply_scroll(self, value) -> None:
        new = max(0.0, min(self._max_scroll(), float(value)))
        if abs(new - self._scroll) > 1e-4:
            self._scroll = new
            self.update()

    def _scroll_to(self, value: float, *, animate: bool = True) -> None:
        target = max(0.0, min(self._max_scroll(), float(value)))
        self._scroll_goal = target
        self._scroll_anim.stop()
        if not animate or abs(self._scroll - target) < 0.5 or not self.isVisible():
            self._apply_scroll(target)
            return
        self._scroll_anim.setStartValue(float(self._scroll))
        self._scroll_anim.setEndValue(target)
        self._scroll_anim.start()

    def _ensure_visible(self, key: str) -> None:
        view_h = self._viewport_h()
        if view_h <= 0.0 or not self._has_scrollbar():
            return
        for index, (k, _name) in enumerate(self._main):
            if k != key:
                continue
            top = float(index * (self.ITEM_H + self.ITEM_GAP))
            bottom = top + self.ITEM_H
            if top < self._scroll:
                self._scroll_to(top, animate=False)
            elif bottom > self._scroll + view_h:
                self._scroll_to(bottom - view_h, animate=False)
            return

    def _drag_to(self, y: float) -> None:
        if not self._dragging_scroll or self._drag_info is None:
            return
        view_h, content, thumb_h = self._drag_info
        usable = view_h - thumb_h
        if usable <= 1e-6:
            return
        top = self._viewport_top()
        thumb_top = max(top, min(top + usable, y - self._drag_offset))
        ratio = (thumb_top - top) / usable
        self._scroll_goal = ratio * (content - view_h)
        self._apply_scroll(self._scroll_goal)

    # ---- 展开 / 收起 ----
    def is_expanded(self) -> bool:
        return self._expanded

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        expanded = bool(expanded) and self._can_expand()
        target = 1.0 if expanded else 0.0
        self._expanded = expanded
        self._exp_anim.stop()
        if not animate or abs(self._progress - target) < 0.001:
            self._apply_progress(target)
            return
        self._exp_anim.setStartValue(float(self._progress))
        self._exp_anim.setEndValue(target)
        self._exp_anim.start()

    def _on_expand_value(self, value) -> None:
        self._apply_progress(float(value))

    def _apply_progress(self, progress: float) -> None:
        self._progress = max(0.0, min(1.0, progress))
        width = int(round(self.WIDTH + (self.EXPANDED_WIDTH - self.WIDTH) * self._progress))
        if width != self.width():
            self.setFixedWidth(width)  # 触发 resizeEvent → 重新排布子控件
        self.toggle.set_progress(self._progress)
        self._layout_children()
        self.update()

    # ---- 布局 ----
    def _layout_children(self) -> None:
        width = float(self.width())
        self.theme_switch.move(
            int(round((width - self.theme_switch.width()) / 2.0)),
            self.height() - 12 - self.theme_switch.height(),
        )

        max_s = self._max_scroll()
        if max_s <= 0.0:
            if self._scroll != 0.0 or self._scroll_goal != 0.0:
                self._scroll_anim.stop()
                self._scroll = 0.0
                self._scroll_goal = 0.0
            self._hover_scroll = False
            self._dragging_scroll = False
            self._drag_info = None
        else:
            if self._scroll > max_s:
                self._scroll = max_s
            if self._scroll_goal > max_s:
                self._scroll_goal = max_s

        btn_h = RailToggle.HEIGHT
        if not self._toggle_visible():
            self.toggle.hide()
            return
        self.toggle.show()
        btn_w = max(
            float(RailToggle.COLLAPSED_W),
            min(float(self.EXPANDED_WIDTH - 28), width - 28.0),
        )
        btn_w = round(btn_w)
        self.toggle.setGeometry(
            int(round((width - btn_w) / 2.0)), self.TOGGLE_TOP, btn_w, btn_h
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if (self._expanded or self._progress > 0.0) and not self._can_expand():
            # 窗口被压得太矮、连展开按钮都放不下：立即收起
            self._exp_anim.stop()
            self._expanded = False
            self._progress = 0.0
            self.toggle.set_progress(0.0)
            if self.width() != self.WIDTH:
                self.setFixedWidth(self.WIDTH)
                return
        self._layout_children()
        self.update()

    def refresh_theme(self) -> None:
        self.update()
        self.theme_switch.update()
        self.toggle.update()

    # ---- 交互 ----
    def select_key(self, key: str) -> None:
        changed = key != self._active
        if changed:
            self._active = key
        self._ensure_visible(key)
        if changed:
            self.update()

    def current_key(self) -> str:
        return self._active

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            thumb = self._scrollbar_thumb()
            if thumb is not None and self._in_scroll_zone(pos):
                self._scroll_anim.stop()
                self._dragging_scroll = True
                self._hover = None
                self._hover_scroll = True
                self.setToolTip("")
                view_h = self._viewport_h()
                thumb_h = thumb.height()
                self._drag_offset = pos.y() - thumb.top() if thumb.contains(pos) else thumb_h / 2.0
                self._drag_info = (view_h, self._content_h(), thumb_h)
                self._drag_to(pos.y())
                self.update()
                return
            key = self._key_at(pos)
            if key:
                self._active = key
                self.update()
                self.chosen.emit(key)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pos = event.position()
        if self._dragging_scroll:
            self._drag_to(pos.y())
            return
        over_scroll = self._in_scroll_zone(pos) and self._scrollbar_thumb() is not None
        key = None if over_scroll else self._key_at(pos)
        changed = False
        if over_scroll != self._hover_scroll:
            self._hover_scroll = over_scroll
            changed = True
        if key != self._hover:
            self._hover = key
            self.setToolTip(self._tips.get(key, "") if key else "")
            changed = True
        if changed:
            self.update()
        if over_scroll:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if key else Qt.CursorShape.ArrowCursor
            )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._dragging_scroll:
            self._dragging_scroll = False
            self._drag_info = None
            self.update()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._hover is not None or self._hover_scroll:
            self._hover = None
            self._hover_scroll = False
            self.setToolTip("")
            if not self._dragging_scroll:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._has_scrollbar():
            event.ignore()
            return
        pixel = event.pixelDelta().y()
        angle = event.angleDelta().y()
        if pixel:
            delta = -float(pixel)
        elif angle:
            delta = -(angle / 120.0) * self.SCROLL_STEP
        else:
            event.ignore()
            return
        self._scroll_to(self._scroll_goal + delta, animate=True)
        event.accept()

    # ---- 绘制 ----
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(theme.RAIL))
        painter.setPen(QPen(QColor(theme.LINE), 1))
        painter.drawLine(self.width() - 1, 0, self.width() - 1, self.height())

        top = self._viewport_top()
        view_h = self._viewport_h()
        if view_h > 0.0 and self._main:
            painter.save()
            painter.setClipRect(QRectF(0.0, top, float(self.width()), view_h))
            for index, (key, _name) in enumerate(self._main):
                self._paint_item(painter, key, self._main_rect(index))
            painter.restore()

        for index, (key, _name) in enumerate(self._bottom):
            self._paint_item(painter, key, self._bottom_rect(index))

        self._paint_scrollbar(painter)
        painter.end()

    def _paint_scrollbar(self, painter: QPainter) -> None:
        track = self._scrollbar_track()
        thumb = self._scrollbar_thumb()
        if track is None or thumb is None:
            return
        base = QColor(theme.RAIL_INK)
        track_color = QColor(base)
        track_color.setAlpha(30)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, 2.0, 2.0)

        thumb_color = QColor(base)
        thumb_color.setAlpha(210 if (self._dragging_scroll or self._hover_scroll) else 130)
        painter.setBrush(thumb_color)
        painter.drawRoundedRect(thumb, 2.0, 2.0)

    def _paint_item(self, painter: QPainter, key: str, rect: QRectF) -> None:
        t = self._progress if not self._compact() else 0.0
        active = key == self._active
        hover = key == self._hover and not active
        item_h = rect.height()
        radius = 8.0 if item_h >= 40.0 else 6.0

        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qc("RAIL_ACTIVE_BG"))
            painter.drawRoundedRect(rect, radius, radius)
            painter.setBrush(QColor(theme.TEAL))
            bar_h = min(30.0, max(14.0, min(item_h, float(self.ITEM_H)) * 0.52))
            painter.drawRoundedRect(
                QRectF(0, rect.center().y() - bar_h / 2.0, 3.4, bar_h), 1.7, 1.7
            )
        elif hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qc("RAIL_HOVER_BG"))
            painter.drawRoundedRect(rect, radius, radius)

        # SVG 图标颜色用具体色值做缓存键，这里直接取最接近的十六进制色
        icon_color = (
            theme.RAIL_ACTIVE_INK if active else (theme.RAIL_HOVER_INK if hover else theme.RAIL_INK)
        )
        renderer = nav_renderer(key, icon_color)
        show_short = item_h >= self.COMPACT_LABEL_MIN_H

        # 图标：收起时居中（带短标签时略偏上），展开后靠左并随进度平移
        if show_short:
            cy_short = rect.center().y() - 9.5
        else:
            cy_short = rect.center().y()
        cx_short = rect.center().x()
        cx_exp = rect.left() + 10.0 + 10.5
        cx = cx_short + (cx_exp - cx_short) * t
        cy = cy_short + (rect.center().y() - cy_short) * t
        icon_sz = 21.0 if show_short else max(12.0, min(21.0, item_h - 2.0))
        renderer.render(
            painter, QRectF(cx - icon_sz / 2.0, cy - icon_sz / 2.0, icon_sz, icon_sz)
        )

        # 短标签（收起态）：展开时较快淡出
        if show_short:
            alpha = max(0.0, 1.0 - t / 0.45)
            if alpha > 0.02:
                painter.save()
                painter.setOpacity(alpha)
                font = theme.ui_font(10, 600 if active else 400)
                font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.2)
                painter.setFont(font)
                painter.setPen(QColor(icon_color))
                painter.drawText(
                    QRectF(rect.left(), rect.center().y() + 5.0, rect.width(), 15.0),
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                    NAV_LABELS.get(key, key),
                )
                painter.restore()

        # 展开态：完整功能名称 + 一句简述，稍晚淡入并轻微左滑到位
        alpha_exp = max(0.0, min(1.0, (t - 0.30) / 0.60))
        if alpha_exp > 0.02 and show_short:
            painter.save()
            painter.setOpacity(alpha_exp)
            slide = (1.0 - t) * 10.0
            text_left = rect.left() + 10.0 + 21.0 + 10.0 + slide
            text_w = max(40.0, rect.right() - 10.0 - text_left)
            name, summary = self._full_names.get(key, (NAV_LABELS.get(key, key), ""))

            painter.setFont(theme.ui_font(12, 600 if active else 500))
            painter.setPen(QColor(icon_color))
            fm = painter.fontMetrics()
            painter.drawText(
                QRectF(text_left, rect.center().y() - 19.0, text_w, 19.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(name, Qt.TextElideMode.ElideRight, int(text_w)),
            )

            if summary:
                sub = QColor(icon_color)
                sub.setAlpha(165)
                painter.setFont(theme.ui_font(10, 400))
                painter.setPen(sub)
                sfm = painter.fontMetrics()
                painter.drawText(
                    QRectF(text_left, rect.center().y() + 1.0, text_w, 16.0),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    sfm.elidedText(summary, Qt.TextElideMode.ElideRight, int(text_w)),
                )
            painter.restore()


# ------------------------------------------------------------------ 可调宽分隔条


class _GripHandle(QSplitterHandle):
    """内容区 / 终端之间的竖向分隔条：细线 + 中央握把，悬停或拖动时亮青绿。"""

    def __init__(self, orientation: Qt.Orientation, parent: QSplitter) -> None:
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setToolTip(
            f"拖动调整内容区与{getattr(parent, 'other_name', '终端')}的宽度比例 · 双击恢复默认"
        )
        self._hover = False
        self._pressed = False

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hover = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            splitter = self.splitter()
            if isinstance(splitter, GripSplitter):
                splitter.reset_requested.emit()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width = float(self.width())
        height = float(self.height())
        center_x = width / 2.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qc("SPLIT_HANDLE"))
        painter.drawRect(QRectF(center_x - 0.5, 0.0, 1.0, height))

        active = self._hover or self._pressed
        grip_h = 46.0 if active else 38.0
        grip_w = 4.0 if active else 3.0
        painter.setBrush(theme.qc("SPLIT_HANDLE_HOVER") if active else theme.qc("SPLIT_HANDLE"))
        painter.drawRoundedRect(
            QRectF(center_x - grip_w / 2.0, (height - grip_h) / 2.0, grip_w, grip_h),
            grip_w / 2.0,
            grip_w / 2.0,
        )
        painter.end()


class GripSplitter(QSplitter):
    """带动手把的分隔器；双击分隔条发 reset_requested。"""

    reset_requested = Signal()

    def __init__(
        self,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(orientation, parent)
        self.setHandleWidth(7)
        self.setChildrenCollapsible(False)
        self.other_name = "终端"

    def createHandle(self) -> QSplitterHandle:  # noqa: N802 - Qt 命名
        return _GripHandle(self.orientation(), self)

    def refresh_theme(self) -> None:
        for index in range(1, self.count()):
            handle = self.handle(index)
            if handle is not None:
                handle.update()


# ------------------------------------------------------------------ 指标条


class MetricStrip(QFrame):
    """四格指标条（字幕 / 视频 / 已配 / 待定），支持 ``compact`` 紧凑样式以嵌入按钮行。"""

    def __init__(
        self,
        specs: Iterable[tuple[str, str]],
        parent: QWidget | None = None,
        *,
        compact: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("metricStrip")
        self.setProperty("compact", compact)
        self.setFixedHeight(36 if compact else 52)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        cell_width = 52 if compact else 64
        cell_padding = 9 if compact else 14
        cell_spacing = 1 if compact else 2
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._values: dict[str, QLabel] = {}
        self._tones: dict[str, str] = {}
        for index, (key, caption) in enumerate(specs):
            if index:
                divider = QFrame(self)
                divider.setObjectName("metricDiv")
                divider.setFixedWidth(1)
                layout.addWidget(divider)
            cell = QWidget(self)
            cell.setMinimumWidth(cell_width)
            column = QVBoxLayout(cell)
            column.setContentsMargins(cell_padding, 0, cell_padding, 0)
            column.setSpacing(cell_spacing)
            column.addStretch(1)
            label = QLabel(caption, cell)
            label.setObjectName("metricLabel")
            value = QLabel("—", cell)
            value.setObjectName("metricValue")
            column.addWidget(label)
            column.addWidget(value)
            column.addStretch(1)
            layout.addWidget(cell)
            self._values[key] = value

    def _apply_tone(self, key: str) -> None:
        label = self._values.get(key)
        if label is None:
            return
        colors = {
            "ok": theme.METRIC_OK,
            "wait": theme.METRIC_WAIT,
            "dim": theme.METRIC_DIM,
        }
        color = colors.get(self._tones.get(key, ""), theme.METRIC_VALUE)
        label.setStyleSheet(f"color: {color};")

    def set_value(self, key: str, text: str, tone: str = "") -> None:
        label = self._values.get(key)
        if label is None:
            return
        label.setText(text)
        self._tones[key] = tone
        self._apply_tone(key)

    def refresh_theme(self) -> None:
        for key in self._values:
            self._apply_tone(key)


# ------------------------------------------------------------------ 目录字段


class FieldBox(QFrame):
    """带右侧「浏览…」块的输入框外壳；聚焦时整圈描边变青。"""

    def __init__(
        self,
        edit: QLineEdit,
        button: QPushButton,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("field")
        self.setFixedHeight(36)
        self._edit = edit
        edit.setParent(self)
        edit.setObjectName("pathEdit")
        button.setParent(self)
        button.setObjectName("browseBtn")
        button.setFixedWidth(58)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(edit, 1)
        layout.addWidget(button, 0)
        edit.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if obj is self._edit:
            if event.type() == QEvent.Type.FocusIn:
                self._set_focused(True)
            elif event.type() == QEvent.Type.FocusOut:
                self._set_focused(False)
        return super().eventFilter(obj, event)

    def _set_focused(self, focused: bool) -> None:
        self.setProperty("focused", "true" if focused else "false")
        self.style().unpolish(self)
        self.style().polish(self)


# ------------------------------------------------------------------ 运行步骤面板


def step_tones() -> dict[str, tuple[str, str, str, str, str]]:
    """tone: (图标字符, 图标字色, 图标描边, 图标底色, 右侧标签色)。"""
    return {
        "done": (
            "✓",
            theme.TEAL,
            theme.STEP_DONE_BORDER,
            theme.STEP_DONE_FILL,
            theme.STEP_TAG_DONE,
        ),
        "attention": (
            "!",
            theme.AMBER,
            theme.STEP_ATTN_BORDER,
            theme.STEP_ATTN_FILL,
            theme.STEP_TAG_ATTN,
        ),
        "idle": (
            "→",
            theme.STEP_IDLE_INK,
            theme.STEP_IDLE_BORDER,
            "transparent",
            theme.STEP_TAG_IDLE,
        ),
        "running": (
            "…",
            theme.BLUE,
            theme.STEP_RUN_BORDER,
            theme.STEP_RUN_FILL,
            theme.STEP_TAG_RUN,
        ),
    }


class StepCard(QFrame):
    """一条运行步骤：圆形状态图标 + 粗体标题 + 灰色细节 + 右对齐标签。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stepCard")
        self.setFixedHeight(40)
        self._state: tuple[str, str, str, str] = ("", "", "idle", "")

        self.icon = QLabel("→", self)
        self.icon.setFixedSize(18, 18)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.label = QLabel("", self)
        self.label.setObjectName("stepLabel")
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label.setMinimumWidth(0)

        self.tag = QLabel("", self)
        self.tag.setObjectName("stepTag")
        self.tag.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(8)
        layout.addWidget(self.icon)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.tag, 0)

        self.update_step("", "", "idle", "")

    def update_step(self, title: str, detail: str = "", tone: str = "idle", tag: str = "") -> None:
        self._state = (title, detail, tone, tag)
        self._apply_state()

    def refresh_theme(self) -> None:
        self._apply_state()

    def _apply_state(self) -> None:
        title, detail, tone, tag = self._state
        glyph, ink, border, fill, tag_color = step_tones().get(tone, step_tones()["idle"])
        self.icon.setText(glyph)
        self.icon.setStyleSheet(
            "QLabel {"
            f" color: {ink}; border: 1px solid {border}; background: {fill};"
            " border-radius: 9px; font-size: 10px; font-weight: 700;"
            "}"
        )
        detail_html = (
            f" <span style='color:{theme.STEP_DETAIL}'>{html.escape(detail)}</span>"
            if detail
            else ""
        )
        self.label.setText(
            f"<b style='color:{theme.TEXT}'>{html.escape(title)}</b>{detail_html}"
        )
        self.label.setToolTip(f"{title} {detail}".strip())
        self.tag.setText(tag)
        self.tag.setStyleSheet(f"color: {tag_color};")


class RunPanel(QWidget):
    """右侧终端下方的「本次运行」：五步流程或单步概览。"""

    TIP_DEFAULT = (
        "每个按钮都会生成一条等价命令，回显在终端里。"
        "执行改名会先询问：删除原字幕（移动），还是保留原字幕（复制）。"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("runPane")
        self._tip_text = self.TIP_DEFAULT

        self.title = QLabel("本次运行 / RUN", self)
        self.title.setObjectName("runTitle")
        self.title.setFont(theme.ui_font(10.5, 600, mono=True, spacing=1.3))
        self.note = QLabel("只读预演，尚未落盘", self)
        self.note.setObjectName("runNote")

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        title_row.addWidget(self.title)
        title_row.addStretch(1)
        title_row.addWidget(self.note)

        self._cards: list[StepCard] = []
        self._steps_layout = QVBoxLayout()
        self._steps_layout.setContentsMargins(0, 0, 0, 0)
        self._steps_layout.setSpacing(7)

        self.tip = QLabel(self.TIP_DEFAULT, self)
        self.tip.setObjectName("dockTip")
        self.tip.setWordWrap(True)
        self.tip.setTextFormat(Qt.TextFormat.PlainText)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(0)
        layout.addLayout(title_row)
        layout.addSpacing(10)
        layout.addLayout(self._steps_layout)
        layout.addStretch(1)
        layout.addWidget(self.tip)

    def _ensure_cards(self, count: int) -> None:
        while len(self._cards) < count:
            card = StepCard(self)
            self._cards.append(card)
            self._steps_layout.addWidget(card)
        while len(self._cards) > count:
            card = self._cards.pop()
            self._steps_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()

    def set_state(self, state: dict) -> None:
        steps = state.get("steps", [])
        note = state.get("note", "")
        self.note.setText(note)
        self._ensure_cards(len(steps))
        for card, spec in zip(self._cards, steps):
            card.update_step(
                spec.get("title", ""),
                spec.get("detail", ""),
                spec.get("tone", "idle"),
                spec.get("tag", ""),
            )
        if state.get("tip"):
            self._tip_text = state["tip"]
        else:
            self._tip_text = self.TIP_DEFAULT
        self.tip.setText(self._tip_text)

    def set_overview(self, title: str, detail: str = "等待操作") -> None:
        self.set_state(
            {
                "note": "当前工具",
                "steps": [
                    {"title": title, "detail": detail, "tone": "idle", "tag": "就绪"},
                ],
            }
        )

    def refresh_theme(self) -> None:
        for card in self._cards:
            card.refresh_theme()
        self.update()


# ------------------------------------------------------------------ 表格状态列委托


class StatusDelegate(QStyledItemDelegate):
    """状态列：左侧 2×13 色条 + 半粗体文字（规则 / AI / 待定 / 已改名）。"""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        color = index.data(Qt.ItemDataRole.ForegroundRole)
        if not isinstance(color, QColor):
            color = opt.palette.color(QPalette.ColorRole.Text)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center_y = opt.rect.center().y() + 0.5
        if text:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(opt.rect.left() + 12, center_y - 6.5, 2, 13), 1, 1)

        font = theme.ui_font(12, 600)
        painter.setFont(font)
        painter.setPen(color)
        text_rect = opt.rect.adjusted(21, 0, -8, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )
        painter.restore()
