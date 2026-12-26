"""书签相关对话框：新建标签（含语义预设色板 / 取色器）、书签编辑、标签管理。"""

from __future__ import annotations

from html import escape as html_escape

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import bookmarks as bm_mod
from . import theme
from .widgets import page_header, set_variant


# ------------------------------------------------------------------ 颜色小工具


def _rgba(color: str, alpha: float) -> str:
    color = bm_mod.normalize_color(color) or bm_mod.DEFAULT_TAG_COLOR
    return (
        f"rgba({int(color[1:3], 16)}, {int(color[3:5], 16)}, "
        f"{int(color[5:7], 16)}, {max(0.0, min(1.0, alpha)):.2f})"
    )


_DOT_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def tag_dot_icon(color: str, size: int = 8) -> QIcon:
    """标签胶囊左侧的圆点图标：自行绘制并居中，避免字体圆点「●」底部被行高裁切。"""
    normalized = bm_mod.normalize_color(color) or bm_mod.DEFAULT_TAG_COLOR
    key = (normalized, int(size))
    cached = _DOT_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(normalized))
    painter.drawEllipse(QRectF(0.0, 0.0, float(size), float(size)))
    painter.end()
    icon = QIcon(pixmap)
    _DOT_ICON_CACHE[key] = icon
    return icon


def tag_chip_style(color: str, *, selected: bool, compact: bool = False) -> str:
    """标签胶囊样式：未选中为细描边 + 淡色底，选中为实心标签色 + 高对比文字。

    注意：QSS 的 min/max-height 只算内容盒，不含 1px 上下描边，因此这里按
    「目标总高 - 2」设置，保证控件实际高度就是目标总高，不被外层容器裁切。
    """
    color = bm_mod.normalize_color(color) or bm_mod.DEFAULT_TAG_COLOR
    height = 28 if compact else 30
    radius = height // 2
    pad = 11 if compact else 13
    inner = height - 2
    if selected:
        ink = bm_mod.contrast_ink(color)
        return (
            f"QPushButton {{ background: {color}; color: {ink}; "
            f"border: 1px solid {color}; border-radius: {radius}px; "
            f"padding: 0 {pad}px; min-height: {inner}px; max-height: {inner}px; "
            "font-size: 12px; font-weight: 600; }"
            f"QPushButton:hover {{ background: {color}; border-color: {ink}; }}"
        )
    text = theme.qc("TEXT_2").name()
    return (
        f"QPushButton {{ background: {_rgba(color, 0.12)}; color: {text}; "
        f"border: 1px solid {_rgba(color, 0.62)}; border-radius: {radius}px; "
        f"padding: 0 {pad}px; min-height: {inner}px; max-height: {inner}px; "
        "font-size: 12px; }"
        f"QPushButton:hover {{ background: {_rgba(color, 0.24)}; "
        f"border-color: {color}; }}"
    )


class TagFlowWidget(QWidget):
    """按可用宽度把标签胶囊自动折行的容器（自行计算位置与固定高度，避免布局最小高度爆炸）。"""

    CHIP_HEIGHT = 28
    HSPACE = 6
    VSPACE = 7

    def __init__(self, parent: QWidget | None = None, *, initial_width: int = 600) -> None:
        super().__init__(parent)
        self._chips: list[QWidget] = []
        self._initial_width = initial_width
        self._last_width = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(60)

    def add_chip(self, chip: QWidget) -> None:
        chip.setParent(self)
        self._chips.append(chip)
        self._layout_chips(self._effective_width())

    def chips(self) -> list[QWidget]:
        return list(self._chips)

    def prepare_width(self, width: int) -> None:
        """在控件尚未拿到真实宽度前，按预估宽度先排一遍，供外层计算弹窗高度。"""
        width = max(120, int(width))
        self._initial_width = width
        if self.width() < 120:
            self._layout_chips(width)

    def _effective_width(self) -> int:
        width = self.width()
        return width if width >= 120 else self._initial_width

    def _layout_chips(self, width: int) -> int:
        x = 0
        y = 0
        line_height = 0
        for chip in self._chips:
            hint = chip.sizeHint()
            chip_w = max(hint.width(), 24)
            # 以控件实际 sizeHint 为准，不再强行压到固定高度，避免描边底边被裁掉
            chip_h = max(self.CHIP_HEIGHT, hint.height())
            if x > 0 and x + chip_w > width:
                x = 0
                y += line_height + self.VSPACE
                line_height = 0
            chip.setGeometry(x, y, chip_w, chip_h)
            x += chip_w + self.HSPACE
            line_height = max(line_height, chip_h)
        total = y + line_height if self._chips else self.CHIP_HEIGHT
        total = max(total, self.CHIP_HEIGHT)
        if total != self.height() or self.maximumHeight() != total:
            self.setFixedHeight(total)
        return total

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        width = self._effective_width()
        if width != self._last_width:
            self._last_width = width
            self._layout_chips(width)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(320, max(self.height(), self.CHIP_HEIGHT))


class PillIconButton(QPushButton):
    """标签胶囊尾部图标按钮：自绘矢量图标，随胶囊墨色自适应，避免字体符号渲染不一致。"""

    SIZE = 22

    def __init__(self, kind: str, ink: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._ink = QColor(ink)
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        # 必须显式写满宽高约束：全局 QPushButton 样式带 min/max-height: 34px，
        # 只靠 setFixedSize 会被样式表顶高，导致图标按钮在胶囊内偏移、悬停底溢出。
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; padding: 0; "
            f"min-width: {self.SIZE}px; max-width: {self.SIZE}px; "
            f"min-height: {self.SIZE}px; max-height: {self.SIZE}px; }}"
        )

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
        if self._hover or self.isDown():
            tint = QColor(self._ink)
            tint.setAlpha(76 if self.isDown() else 44)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        ink = QColor(self._ink)
        ink.setAlpha(235)
        pen = QPen(ink, 1.7 if self._kind == "delete" else 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._kind == "move":
            self._draw_move(painter)
        else:
            self._draw_delete(painter)
        painter.end()

    @staticmethod
    def _draw_move(painter: QPainter) -> None:
        """改组图标：带向右箭头的文件夹（移到其他分组），在 22x22 按钮内几何居中。"""
        folder = QPainterPath()
        folder.moveTo(4.9, 6.5)
        folder.lineTo(8.3, 6.5)
        folder.lineTo(9.5, 7.8)
        folder.lineTo(17.1, 7.8)
        folder.lineTo(17.1, 15.5)
        folder.lineTo(4.9, 15.5)
        folder.closeSubpath()
        painter.drawPath(folder)
        painter.drawLine(QPointF(7.3, 11.9), QPointF(13.5, 11.9))
        painter.drawLine(QPointF(11.5, 9.9), QPointF(13.6, 11.9))
        painter.drawLine(QPointF(11.5, 13.9), QPointF(13.6, 11.9))

    @staticmethod
    def _draw_delete(painter: QPainter) -> None:
        """删除图标：圆头叉号。"""
        painter.drawLine(QPointF(7.4, 7.4), QPointF(14.6, 14.6))
        painter.drawLine(QPointF(14.6, 7.4), QPointF(7.4, 14.6))


class TagPill(QWidget):
    """标签胶囊：整体为标签主色的实心胶囊，可把操作图标内嵌进尾部。

    - 主体 `name_button`：点击触发改色（沿用原胶囊交互与提示）。
    - `actions=True` 时尾部依次嵌入细分隔线、改组图标、删除图标；
      图标与文字同用高对比墨色，背景透明，看起来就是胶囊本身的一部分。
    """

    HEIGHT = 28

    def __init__(
        self,
        name: str,
        color: str,
        parent: QWidget | None = None,
        *,
        actions: bool = False,
    ) -> None:
        super().__init__(parent)
        normalized = bm_mod.normalize_color(color) or bm_mod.DEFAULT_TAG_COLOR
        self._color = QColor(normalized)
        ink = bm_mod.contrast_ink(normalized)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 0, 5 if actions else 11, 0)
        layout.setSpacing(1)

        self.name_button = QPushButton(name, self)
        self.name_button.setIcon(tag_dot_icon(ink))
        self.name_button.setIconSize(QSize(8, 8))
        self.name_button.setObjectName("tagPillName")
        self.name_button.setFlat(True)
        self.name_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.name_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.name_button.setStyleSheet(
            f"QPushButton#tagPillName {{ background: transparent; border: none; "
            f"color: {ink}; padding: 0 1px; min-height: 22px; max-height: 22px; "
            "font-size: 12px; font-weight: 600; }"
        )
        self.name_button.ensurePolished()
        layout.addWidget(self.name_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.separator: QFrame | None = None
        self.move_button: PillIconButton | None = None
        self.delete_button: PillIconButton | None = None
        if actions:
            self.separator = QFrame(self)
            self.separator.setFixedSize(1, 12)
            self.separator.setStyleSheet(f"background: {_rgba(ink, 0.32)}; border: none;")
            layout.addWidget(self.separator, 0, Qt.AlignmentFlag.AlignVCenter)

            self.move_button = PillIconButton("move", ink, self)
            self.move_button.setObjectName("tagMoveBtn")
            self.move_button.setAccessibleName(f"改组 {name}")
            self.move_button.setToolTip(f"改组：把「{name}」移到其他标签分组")
            layout.addWidget(self.move_button, 0, Qt.AlignmentFlag.AlignVCenter)

            self.delete_button = PillIconButton("delete", ink, self)
            self.delete_button.setObjectName("tagDeleteBtn")
            self.delete_button.setAccessibleName(f"删除 {name}")
            self.delete_button.setToolTip(f"删除自定义标签「{name}」")
            layout.addWidget(self.delete_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = self.HEIGHT / 2 - 0.5
        painter.drawRoundedRect(rect, radius, radius)
        painter.end()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        layout = self.layout()
        width = layout.sizeHint().width() if layout is not None else 80
        return QSize(max(width, 48), self.HEIGHT)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 点击胶囊空白边距也等同于点击标签主体（改颜色）；尾部图标自行消费事件
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.name_button.click()
        super().mouseReleaseEvent(event)


class ColorSwatchPicker(QWidget):
    """语义预设色板 + 十六进制输入 + 取色器。"""

    color_changed = Signal(str)

    COLUMNS = 9

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        initial: str = "",
    ) -> None:
        super().__init__(parent)
        self._color = bm_mod.normalize_color(initial)
        self._syncing = False
        self._swatches: list[tuple[QPushButton, str]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)
        for index, (name, hex_value) in enumerate(bm_mod.PRESET_COLORS):
            button = QPushButton(self)
            button.setFixedSize(24, 24)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"{name} · {hex_value}")
            button.setAccessibleName(f"预设颜色 {name} {hex_value}")
            button.clicked.connect(
                lambda _checked=False, value=hex_value: self.set_color(value)
            )
            grid.addWidget(button, index // self.COLUMNS, index % self.COLUMNS)
            self._swatches.append((button, hex_value))
        root.addLayout(grid)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.preview = QLabel(self)
        self.preview.setFixedSize(22, 22)
        self.preview.setToolTip("当前颜色")
        row.addWidget(self.preview)

        self.hex_edit = QLineEdit(self)
        self.hex_edit.setPlaceholderText("#RRGGBB")
        self.hex_edit.setMaximumWidth(110)
        self.hex_edit.setProperty("mono", True)
        self.hex_edit.setToolTip("也可以直接输入十六进制色值，例如 #FF6B35")
        self.hex_edit.textChanged.connect(self._on_hex_changed)
        row.addWidget(self.hex_edit)

        self.pick_btn = QPushButton("取色器…", self)
        self.pick_btn.setToolTip("打开系统取色器选择任意颜色")
        self.pick_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_btn.clicked.connect(self._pick_with_dialog)
        row.addWidget(self.pick_btn)

        self.hex_label = QLabel("未选择颜色", self)
        self.hex_label.setProperty("role", "hint")
        row.addWidget(self.hex_label)
        row.addStretch(1)
        root.addLayout(row)

        self._sync_ui(emit=False)

    def color(self) -> str:
        return self._color

    def set_color(self, value: str) -> None:
        normalized = bm_mod.normalize_color(value)
        if not normalized:
            return
        changed = normalized != self._color
        self._color = normalized
        self._sync_ui(emit=changed)

    def _sync_ui(self, *, emit: bool) -> None:
        self._syncing = True
        try:
            self.hex_edit.setText(self._color)
            self.hex_edit.setCursorPosition(0)
        finally:
            self._syncing = False
        for button, hex_value in self._swatches:
            selected = hex_value == self._color
            edge = theme.qc("TEXT").name() if selected else theme.qc("LINE_2").name()
            width = 2 if selected else 1
            button.setStyleSheet(
                f"QPushButton {{ background: {hex_value}; border: {width}px solid {edge}; "
                "border-radius: 6px; padding: 0; min-height: 0; }"
            )
        if self._color:
            ink = bm_mod.contrast_ink(self._color)
            self.preview.setStyleSheet(
                f"background: {self._color}; border: 1px solid {theme.qc('LINE_2').name()}; "
                f"border-radius: 11px; color: {ink}; font-size: 11px;"
            )
            self.preview.setText("✓")
            self.hex_label.setText(self._color)
        else:
            self.preview.setStyleSheet(
                f"background: transparent; border: 1px dashed {theme.qc('LINE_2').name()}; "
                "border-radius: 11px;"
            )
            self.preview.setText("")
            self.hex_label.setText("未选择颜色")
        if emit:
            self.color_changed.emit(self._color)

    def _on_hex_changed(self, text: str) -> None:
        if self._syncing:
            return
        normalized = bm_mod.normalize_color(text)
        if not normalized:
            return
        if normalized == self._color:
            return
        self._color = normalized
        self._sync_ui(emit=True)

    def _pick_with_dialog(self) -> None:
        start = QColor(self._color or "#FF6B35")
        picked = QColorDialog.getColor(start, self, "选择标签颜色")
        if picked.isValid():
            self.set_color(picked.name())


# ------------------------------------------------------------------ 新建标签


class TagCreateDialog(QDialog):
    """新建自定义标签：名称全局唯一 + 必须选择颜色 + 可选所属标签分组。"""

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
        *,
        initial_name: str = "",
        initial_color: str = "",
        initial_group: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.created_tag: dict | None = None
        self.groups_changed = False
        self.setWindowTitle("新建标签")
        self.setModal(True)
        self.setMinimumWidth(480)
        self._apply_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                "新建标签",
                "自定义标签名称、显示颜色与所属标签分组；默认标签与自定义标签全局唯一，不能重复创建。",
                dialog=True,
            )
        )

        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("标签名称，例如「作画神回」")
        self.name_edit.setMaxLength(bm_mod.TAG_NAME_MAX)
        self.name_edit.setText(initial_name)
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.textChanged.connect(self._refresh_state)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_label = QLabel("标签名称", self)
        name_label.setFixedWidth(64)
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        root.addLayout(name_row)

        group_row = QHBoxLayout()
        group_row.setSpacing(8)
        group_label = QLabel("标签分组", self)
        group_label.setFixedWidth(64)
        group_row.addWidget(group_label)
        self.group_combo = QComboBox(self)
        self.group_combo.setToolTip(
            "标签在选择器里的归类；默认放进「自定义」分组，也可归入内置分组或自建标签分组"
        )
        self.group_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.group_combo.setMinimumContentsLength(8)
        self.group_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._fill_groups(initial_group)
        group_row.addWidget(self.group_combo, 1)
        self.new_group_btn = QPushButton("＋ 新建分组", self)
        self.new_group_btn.setObjectName("bmSmallBtn")
        self.new_group_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_group_btn.setToolTip("创建自定义标签分组，创建后自动选中")
        self.new_group_btn.clicked.connect(self._open_new_group_dialog)
        group_row.addWidget(self.new_group_btn, 0)
        root.addLayout(group_row)

        color_label = QLabel("显示颜色", self)
        root.addWidget(color_label)
        self.color_picker = ColorSwatchPicker(self, initial=initial_color)
        self.color_picker.color_changed.connect(lambda _c: self._refresh_state())
        root.addWidget(self.color_picker)

        self.error_label = QLabel("", self)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {theme.qc('ERROR_INK').name()}; font-size: 12px;"
        )
        self.error_label.hide()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("创建标签", self)
        self.save_btn.setDefault(True)
        set_variant(self.save_btn, "primary")
        self.save_btn.clicked.connect(self._submit)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.save_btn)
        root.addLayout(buttons)

        self._refresh_state()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
QPushButton#bmSmallBtn {
    min-height: 30px; max-height: 30px; padding: 0 11px; font-size: 12px;
    border-radius: 6px;
}
"""
        )

    def _fill_groups(self, selected: object = "") -> None:
        target = str(selected or "")
        if target == bm_mod.CUSTOM_GROUP:
            target = ""
        self.group_combo.blockSignals(True)
        try:
            self.group_combo.clear()
            self.group_combo.addItem(bm_mod.CUSTOM_GROUP, "")
            for group in self.store.tag_group_names():
                if group == bm_mod.CUSTOM_GROUP:
                    continue
                self.group_combo.addItem(group, group)
            index = self.group_combo.findData(target) if target else 0
            if index < 0:
                index = 0
            self.group_combo.setCurrentIndex(index)
        finally:
            self.group_combo.blockSignals(False)

    def _open_new_group_dialog(self) -> None:
        dialog = TagGroupNameDialog(self.store, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_group:
            return
        self.groups_changed = True
        self._fill_groups(dialog.result_group["name"])

    def _show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def _refresh_state(self) -> None:
        name = bm_mod.clean_tag_name(self.name_edit.text())
        message = ""
        if name and self.store.find_tag(name) is not None:
            message = f"标签「{name}」已存在；默认标签与自定义标签全局唯一，不能重复创建。"
        elif (
            name
            and self.store.find_tag(name) is None
            and self.store.find_tag(name.casefold()) is not None
        ):
            message = f"标签「{name}」已存在。"
        self._show_error(message)
        self.save_btn.setEnabled(bool(name) and bool(self.color_picker.color()) and not message)

    def _submit(self) -> None:
        try:
            tag = self.store.create_tag(
                self.name_edit.text(),
                self.color_picker.color(),
                group=str(self.group_combo.currentData() or ""),
            )
        except ValueError as exc:
            self._show_error(str(exc))
            return
        self.created_tag = dict(tag)
        self.accept()


class TagGroupNameDialog(QDialog):
    """新建 / 重命名自定义标签分组：名称非空、唯一，不能与内置分组或「自定义」重名。"""

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
        *,
        initial_name: str = "",
        rename_from: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.rename_from = str(rename_from or "")
        self.result_group: dict | None = None
        editing = bool(self.rename_from)
        title = "重命名标签分组" if editing else "新建标签分组"
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                title,
                "标签分组用于在标签选择器和「标签管理」窗口中归类自定义标签。"
                if not editing
                else "修改分组名称会同步更新该分组下的全部自定义标签。",
                dialog=True,
            )
        )

        panel = QFrame(self)
        panel.setObjectName("optionPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(12, 10, 12, 12)
        panel_layout.setSpacing(6)
        caption = QLabel("分组名称", panel)
        caption.setProperty("role", "hint")
        panel_layout.addWidget(caption)
        self.name_edit = QLineEdit(panel)
        self.name_edit.setPlaceholderText("例如「我喜欢的」「剧情神回」")
        self.name_edit.setMaxLength(bm_mod.TAG_GROUP_NAME_MAX)
        self.name_edit.setText(initial_name)
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.textChanged.connect(self._refresh_state)
        panel_layout.addWidget(self.name_edit)
        root.addWidget(panel)

        self.error_label = QLabel("", self)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {theme.qc('ERROR_INK').name()}; font-size: 12px;"
        )
        self.error_label.hide()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("保存分组" if editing else "创建分组", self)
        self.save_btn.setDefault(True)
        set_variant(self.save_btn, "primary")
        self.save_btn.clicked.connect(self._submit)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.save_btn)
        root.addLayout(buttons)

        self._refresh_state()
        self.name_edit.setFocus()

    def _refresh_state(self) -> None:
        name = bm_mod.clean_tag_name(self.name_edit.text())
        message = ""
        if name:
            try:
                self.store._validate_tag_group_name(name, exclude=self.rename_from)
            except ValueError as exc:
                message = str(exc)
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))
        self.save_btn.setEnabled(bool(name) and not message)

    def _submit(self) -> None:
        try:
            if self.rename_from:
                self.result_group = self.store.rename_tag_group(
                    self.rename_from, self.name_edit.text()
                )
            else:
                self.result_group = self.store.create_tag_group(self.name_edit.text())
        except ValueError as exc:
            self.error_label.setText(str(exc))
            self.error_label.setVisible(True)
            return
        self.accept()


class TagGroupMoveDialog(QDialog):
    """把自定义标签移到其他标签分组（内置分组 / 自建分组 /「自定义」）。"""

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        tag_name: str,
        parent: QWidget | None = None,
        *,
        current_group: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.tag_name = str(tag_name)
        self.result_group: str | None = None
        self.setWindowTitle("移动标签分组")
        self.setModal(True)
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                "移动标签分组",
                f"把「{html_escape(self.tag_name)}」移到所选分组；只影响标签的归类展示，"
                "不影响已添加的书签。",
                dialog=True,
            )
        )

        row = QHBoxLayout()
        row.setSpacing(8)
        caption = QLabel("目标分组", self)
        caption.setFixedWidth(64)
        row.addWidget(caption)
        self.group_combo = QComboBox(self)
        self.group_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.group_combo.setMinimumContentsLength(8)
        self.group_combo.addItem(bm_mod.CUSTOM_GROUP, "")
        for group in store.tag_group_names():
            if group == bm_mod.CUSTOM_GROUP:
                continue
            self.group_combo.addItem(group, group)
        current = str(current_group or "")
        if current == bm_mod.CUSTOM_GROUP:
            current = ""
        index = self.group_combo.findData(current)
        if index >= 0:
            self.group_combo.setCurrentIndex(index)
        row.addWidget(self.group_combo, 1)
        root.addLayout(row)

        self.error_label = QLabel("", self)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {theme.qc('ERROR_INK').name()}; font-size: 12px;"
        )
        self.error_label.hide()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("移动", self)
        self.save_btn.setDefault(True)
        set_variant(self.save_btn, "primary")
        self.save_btn.clicked.connect(self._submit)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.save_btn)
        root.addLayout(buttons)

    def _submit(self) -> None:
        group = str(self.group_combo.currentData() or "")
        try:
            self.store.set_custom_tag_group(self.tag_name, group)
        except ValueError as exc:
            self.error_label.setText(str(exc))
            self.error_label.setVisible(True)
            return
        self.result_group = group
        self.accept()


# ------------------------------------------------------------------ 标签选择器


class TagPicker(QWidget):
    """多选标签：默认标签按组流式折行展示，支持新建自定义标签与调整主标签（第一个标签）。"""

    changed = Signal()

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
        *,
        selected: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self._selected: list[str] = []
        self._chips: dict[str, QPushButton] = {}
        self._chips_host: QWidget | None = None
        self._syncing_combo = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self._root = root

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.title_label = QLabel("书签标签", self)
        self.title_label.setProperty("role", "section")
        top.addWidget(self.title_label, 0)
        self.selection_label = QLabel("至少选 1 个", self)
        self.selection_label.setObjectName("bmSelectPill")
        self.selection_label.setProperty("state", "warn")
        top.addWidget(self.selection_label, 0)
        top.addStretch(1)
        self.primary_label = QLabel("主标签", self)
        self.primary_label.setProperty("role", "hint")
        top.addWidget(self.primary_label, 0)
        self.primary_combo = QComboBox(self)
        self.primary_combo.setMinimumWidth(150)
        self.primary_combo.setMaximumWidth(220)
        # 主标签名最长可达 24 字，不能让下拉按最长项把整行撑宽
        self.primary_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.primary_combo.setMinimumContentsLength(6)
        self.primary_combo.setIconSize(QSize(12, 12))
        self.primary_combo.setToolTip(
            "进度条上的书签刻度与标签主色取主标签颜色；默认是第一个选中的标签，可在这里调整"
        )
        self.primary_combo.currentIndexChanged.connect(self._on_primary_index)
        top.addWidget(self.primary_combo, 0)
        self.new_btn = QPushButton("＋ 新建标签", self)
        self.new_btn.setObjectName("bmSmallBtn")
        self.new_btn.setToolTip("创建自定义标签（名称不可重复，必须选择颜色）")
        self.new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_btn.clicked.connect(self.create_tag)
        top.addWidget(self.new_btn, 0)
        root.addLayout(top)

        self.hint_label = QLabel(
            "点击标签选中 / 取消，可多选；★ 表示主标签（进度条刻度颜色）。", self
        )
        self.hint_label.setProperty("role", "hint")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        self.set_selected(selected or [])

    # ---- 数据 ----

    def selected_tags(self) -> list[str]:
        return list(self._selected)

    def primary_tag(self) -> str:
        return self._selected[0] if self._selected else ""

    def set_selected(self, tags: list[str]) -> None:
        canonical: list[str] = []
        seen: set[str] = set()
        for raw in tags or []:
            tag = self.store.find_tag(raw)
            if tag is None:
                continue
            name = str(tag["name"])
            if name in seen:
                continue
            seen.add(name)
            canonical.append(name)
        self._selected = canonical
        self._rebuild()

    def create_tag(self) -> None:
        dialog = TagCreateDialog(self.store, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if accepted and dialog.created_tag:
            name = str(dialog.created_tag["name"])
            if name not in self._selected:
                self._selected.append(name)
        if accepted or dialog.groups_changed:
            # 仅在「新建标签」里新建了标签分组时，也要把新分组刷新出来
            self._rebuild()
            self.changed.emit()

    def _toggle(self, name: str) -> None:
        if name in self._selected:
            self._selected = [item for item in self._selected if item != name]
        else:
            self._selected.append(name)
        self._rebuild()
        self.changed.emit()

    def _on_primary_index(self, index: int) -> None:
        if self._syncing_combo or index <= 0:
            return
        if not 0 <= index < len(self._selected):
            return
        name = self._selected[index]
        self._selected = [name] + [item for item in self._selected if item != name]
        self._rebuild()
        self.changed.emit()

    # ---- 重建界面 ----

    def _rebuild(self) -> None:
        if self._chips_host is not None:
            self._root.removeWidget(self._chips_host)
            self._chips_host.setParent(None)
            self._chips_host.deleteLater()
        self._chips = {}
        host = QWidget(self)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(9)

        tags = self.store.all_tags()
        by_group: dict[str, list[dict]] = {}
        for tag in tags:
            by_group.setdefault(str(tag["group"]), []).append(tag)

        group_order = self.store.tag_group_names()
        for group in group_order:
            items = by_group.get(group) or []
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            label = QLabel(group, host)
            label.setProperty("role", "hint")
            label.setFixedWidth(82)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            label.setContentsMargins(0, 4, 0, 0)
            label.setToolTip(group)
            row.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
            if not items:
                if group == bm_mod.CUSTOM_GROUP:
                    empty_text = "暂无自定义标签，点右上角「＋ 新建标签」创建"
                else:
                    empty_text = "暂无标签；新建自定义标签时可选择这个标签分组"
                empty = QLabel(empty_text, host)
                empty.setProperty("role", "hint")
                empty.setWordWrap(True)
                empty.setContentsMargins(0, 4, 0, 0)
                row.addWidget(empty, 1, Qt.AlignmentFlag.AlignTop)
                layout.addLayout(row)
                continue
            flow_host = TagFlowWidget(host)
            for tag in items:
                name = str(tag["name"])
                color = str(tag["color"])
                selected = name in self._selected
                is_primary = selected and bool(self._selected) and self._selected[0] == name
                prefix = "★ " if is_primary else ("✓ " if selected else "")
                chip = QPushButton(f"{prefix}{name}", flow_host)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                chip.setStyleSheet(tag_chip_style(color, selected=selected, compact=True))
                tip = f"{name} · {color}"
                if selected:
                    tip += "（已选；点击取消）"
                else:
                    tip += "（点击选中）"
                chip.setToolTip(tip)
                chip.clicked.connect(lambda _checked=False, value=name: self._toggle(value))
                flow_host.add_chip(chip)
                self._chips[name] = chip
            row.addWidget(flow_host, 1)
            layout.addLayout(row)

        self._root.addWidget(host)
        self._chips_host = host
        self._rebuild_primary_combo()
        if self._selected:
            self.selection_label.setText(f"已选 {len(self._selected)} 个标签")
            self.selection_label.setProperty("state", "ok")
        else:
            self.selection_label.setText("至少选 1 个")
            self.selection_label.setProperty("state", "warn")
        self.selection_label.style().unpolish(self.selection_label)
        self.selection_label.style().polish(self.selection_label)
        self.selection_label.update()
        self.primary_label.setEnabled(bool(self._selected))
        self.primary_combo.setEnabled(bool(self._selected))

    def _rebuild_primary_combo(self) -> None:
        self._syncing_combo = True
        try:
            self.primary_combo.clear()
            for name in self._selected:
                color = self.store.tag_color(name)
                self.primary_combo.addItem(name, name)
                index = self.primary_combo.count() - 1
                self.primary_combo.setItemData(
                    index, QColor(color), Qt.ItemDataRole.DecorationRole
                )
            self.primary_combo.setCurrentIndex(0 if self._selected else -1)
        finally:
            self._syncing_combo = False


# ------------------------------------------------------------------ 颜色选择小对话框


class ColorChoiceDialog(QDialog):
    """修改标签颜色：语义预设色板 + 取色器；默认标签可恢复内置默认色。"""

    def __init__(
        self,
        title: str,
        initial_color: str,
        parent: QWidget | None = None,
        *,
        allow_reset: bool = False,
    ) -> None:
        super().__init__(parent)
        self.reset_requested = False
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(
            page_header(title, "点选语义预设色板，或用「取色器…」选择任意颜色。", dialog=True)
        )
        self.picker = ColorSwatchPicker(self, initial=initial_color)
        root.addWidget(self.picker)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.reset_btn = QPushButton("恢复默认", self)
        self.reset_btn.setVisible(bool(allow_reset))
        self.reset_btn.clicked.connect(self._on_reset)
        buttons.addWidget(self.reset_btn)
        buttons.addStretch(1)
        cancel = QPushButton("取消", self)
        cancel.clicked.connect(self.reject)
        ok = QPushButton("确定", self)
        ok.setDefault(True)
        set_variant(ok, "primary")
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        root.addLayout(buttons)

    def _on_reset(self) -> None:
        self.reset_requested = True
        self.accept()

    def selected_color(self) -> str:
        return self.picker.color()


# ------------------------------------------------------------------ 书签编辑 / 添加


def _catalog_label(entry: dict) -> str:
    anime = str(entry.get("anime") or "").strip()
    season = str(entry.get("season") or "").strip()
    episode = str(entry.get("episode") or "").strip()
    name = str(entry.get("name") or "").strip()
    head = f"《{anime}》" if anime else "（未归类）"
    bits = [head]
    if season:
        bits.append(season)
    if episode:
        bits.append(episode)
    if name and name not in {anime, season, episode}:
        bits.append(name)
    return " · ".join(bit for bit in bits if bit)


class BookmarkEditDialog(QDialog):
    """添加 / 编辑书签：标签与说明备注两行核心输入，布局按卡片分区。

    播放器内添加时视频与时间点由播放器锁定（封面卡展示）；书签管理页编辑时
    额外提供视频、时间点与书签分组选择。
    """

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
        *,
        bookmark: dict | None = None,
        video_path: str = "",
        position_ms: int = 0,
        meta: dict | None = None,
        catalog: list[dict] | None = None,
        default_group: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self._bookmark = dict(bookmark) if bookmark is not None else None
        self._catalog = list(catalog) if catalog is not None else None
        self._manager_mode = self._catalog is not None
        self._default_group = str(default_group or "").strip()
        self._fixed = {
            "video_path": str(video_path or ""),
            "position_ms": max(0, int(position_ms or 0)),
            "anime": str((meta or {}).get("anime") or "").strip(),
            "season": str((meta or {}).get("season") or "").strip(),
            "season_index": int((meta or {}).get("season_index") or 0),
            "episode": str((meta or {}).get("episode") or "").strip(),
            "work_id": str((meta or {}).get("work_id") or "").strip(),
        }
        self.result_bookmark: dict | None = None
        self._catalog_index = 0
        self._sized = False

        editing = self._bookmark is not None
        self.setWindowTitle("编辑书签" if editing else "添加书签")
        self.setModal(True)
        self.setMinimumWidth(720)
        self._apply_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 14)
        root.setSpacing(12)
        self.header_widget = page_header(
            "编辑书签" if editing else "添加书签",
            "选择标签并填写说明备注；进度条刻度使用主标签颜色，主标签与备注均可调整。",
            dialog=True,
        )
        root.addWidget(self.header_widget)

        # ---- 可滚动主体：上下文 / 标签 / 备注 ----
        self.body_scroll = QScrollArea(self)
        self.body_scroll.setWidgetResizable(True)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body_scroll.setMinimumHeight(140)
        self._body = QWidget()
        self._body.setObjectName("bmDialogBody")
        body_layout = QVBoxLayout(self._body)
        body_layout.setContentsMargins(0, 0, 4, 0)
        body_layout.setSpacing(10)
        self.body_scroll.setWidget(self._body)
        self.body_scroll.viewport().setAutoFillBackground(False)
        root.addWidget(self.body_scroll, 1)

        self.video_combo: QComboBox | None = None
        self.time_edit: QLineEdit | None = None
        self.info_label: QLabel | None = None
        self.group_combo: QComboBox | None = None
        self.new_group_btn: QPushButton | None = None

        body_layout.addWidget(self._build_context_card())

        # ---- 书签标签（卡片） ----
        tag_card = QFrame(self._body)
        tag_card.setObjectName("bmCard")
        tag_layout = QVBoxLayout(tag_card)
        tag_layout.setContentsMargins(14, 12, 14, 12)
        tag_layout.setSpacing(0)
        self.tag_picker = TagPicker(
            store,
            tag_card,
            selected=list(self._bookmark.get("tags") or []) if self._bookmark else [],
        )
        tag_layout.addWidget(self.tag_picker)
        body_layout.addWidget(tag_card)

        # ---- 说明备注（卡片） ----
        note_card = QFrame(self._body)
        note_card.setObjectName("bmCard")
        note_layout = QVBoxLayout(note_card)
        note_layout.setContentsMargins(14, 12, 14, 12)
        note_layout.setSpacing(8)
        note_head = QHBoxLayout()
        note_head.setContentsMargins(0, 0, 0, 0)
        note_head.setSpacing(8)
        note_title = QLabel("说明备注", note_card)
        note_title.setObjectName("bmCardTitle")
        note_head.addWidget(note_title, 0)
        note_aux = QLabel("可选，可留空", note_card)
        note_aux.setObjectName("bmCardAux")
        note_head.addWidget(note_aux, 0)
        note_head.addStretch(1)
        note_layout.addLayout(note_head)
        self.note_edit = QPlainTextEdit(note_card)
        self.note_edit.setObjectName("needEdit")
        self.note_edit.setPlaceholderText("记录添加书签的理由、看点或其他备注（可留空）")
        self.note_edit.setFixedHeight(72)
        self.note_edit.setTabChangesFocus(True)
        if self._bookmark is not None:
            self.note_edit.setPlainText(str(self._bookmark.get("note") or ""))
        note_layout.addWidget(self.note_edit)
        body_layout.addWidget(note_card)
        body_layout.addStretch(1)

        # ---- 错误提示（滚动区外、按钮上方，始终可见） ----
        self.error_label = QLabel("", self)
        self.error_label.setObjectName("bmErrorBox")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)

        # ---- 底部操作栏 ----
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(10)
        self.footer_hint = QLabel("保存后可在「书签管理」中统一查看与编辑", self)
        self.footer_hint.setProperty("role", "hint")
        footer.addWidget(self.footer_hint, 0)
        footer.addStretch(1)
        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setMinimumWidth(84)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("保存书签", self)
        self.save_btn.setDefault(True)
        self.save_btn.setMinimumWidth(116)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_variant(self.save_btn, "primary")
        self.save_btn.clicked.connect(self._submit)
        footer.addWidget(self.cancel_btn, 0)
        footer.addWidget(self.save_btn, 0)
        root.addLayout(footer)

        self._on_catalog_changed(self.video_combo.currentIndex() if self.video_combo else 0)
        self._fit_to_screen()

    # ---- 样式 ----

    def _apply_style(self) -> None:
        teal = theme.qc("TEAL").name()
        amber = theme.qc("AMBER").name()
        red = theme.qc("ERROR_INK").name()
        self.setStyleSheet(
            f"""
QFrame#bmCard {{
    background: {theme.qc("PANEL").name()};
    border: 1px solid {theme.qc("CARD_LINE").name()};
    border-radius: 10px;
}}
QLabel#bmAnimeName {{ font-size: 15px; font-weight: 600; color: {theme.qc("TITLE").name()}; }}
QLabel#bmMeta {{ font-size: 12px; color: {theme.qc("TEXT_2").name()}; }}
QLabel#bmCaption {{ font-size: 11px; color: {theme.qc("HINT").name()}; }}
QLabel#bmCardTitle {{ font-size: 13px; font-weight: 600; color: {theme.qc("SECTION").name()}; }}
QLabel#bmCardAux {{ font-size: 11px; color: {theme.qc("HINT").name()}; }}
QLabel#bmSelectPill {{
    font-size: 11px; font-weight: 600; border-radius: 9px; padding: 2px 9px;
}}
QLabel#bmSelectPill[state="ok"] {{
    background: {_rgba(teal, 0.14)}; border: 1px solid {_rgba(teal, 0.38)}; color: {teal};
}}
QLabel#bmSelectPill[state="warn"] {{
    background: {_rgba(amber, 0.12)}; border: 1px solid {_rgba(amber, 0.38)}; color: {amber};
}}
QPushButton#bmSmallBtn {{
    min-height: 28px; max-height: 28px; padding: 0 11px; font-size: 11.5px;
    border-radius: 6px;
}}
QLabel#bmErrorBox {{
    color: {red}; background: {_rgba(red, 0.10)};
    border: 1px solid {_rgba(red, 0.32)}; border-radius: 6px;
    padding: 6px 10px; font-size: 12px;
}}
"""
        )

    # ---- 顶部上下文卡片 ----

    def _build_context_card(self) -> QFrame:
        self._apply_fixed_from_bookmark_if_needed()
        card = QFrame(self._body)
        card.setObjectName("bmCard")
        if self._manager_mode:
            self._build_manager_context(card)
        else:
            self._build_player_context(card)
        return card

    def _apply_fixed_from_bookmark_if_needed(self) -> None:
        if self._bookmark is None or self._manager_mode:
            return
        self._fixed = {
            "video_path": str(self._bookmark.get("video_path") or ""),
            "position_ms": max(0, int(self._bookmark.get("position_ms") or 0)),
            "anime": str(self._bookmark.get("anime") or "").strip(),
            "season": str(self._bookmark.get("season") or "").strip(),
            "season_index": int(self._bookmark.get("season_index") or 0),
            "episode": str(self._bookmark.get("episode") or "").strip(),
            "work_id": str(self._bookmark.get("work_id") or "").strip(),
        }

    def _build_player_context(self, card: QFrame) -> None:
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)
        anime = self._fixed["anime"]
        title = QLabel(f"《{anime}》" if anime else "未分类动漫", card)
        title.setObjectName("bmAnimeName")
        title.setWordWrap(True)
        left.addWidget(title)

        clock = bm_mod.format_clock(self._fixed["position_ms"])
        plain_bits: list[str] = []
        html_bits: list[str] = []
        if self._fixed["season"]:
            plain_bits.append(self._fixed["season"])
            html_bits.append(html_escape(self._fixed["season"]))
        if self._fixed["episode"]:
            plain_bits.append(self._fixed["episode"])
            html_bits.append(html_escape(self._fixed["episode"]))
        plain_bits.append(clock)
        html_bits.append(
            f"<span style='color:{theme.qc('TEAL').name()}; font-family:"
            f"\'Cascadia Mono\', Consolas, monospace; font-weight:700;'>{clock}</span>"
        )
        self.info_label = QLabel(" · ".join(html_bits), card)
        self.info_label.setObjectName("bmMeta")
        self.info_label.setTextFormat(Qt.TextFormat.RichText)
        self.info_label.setWordWrap(True)
        self.info_label.setToolTip(
            " · ".join(plain_bits) + "\n" + str(self._fixed["video_path"])
        )
        left.addWidget(self.info_label)
        layout.addLayout(left, 1)
        key_tip = QLabel("播放器内按 T 可再次添加", card)
        key_tip.setObjectName("bmCaption")
        layout.addWidget(key_tip, 0, Qt.AlignmentFlag.AlignTop)

    def _build_manager_context(self, card: QFrame) -> None:
        editing = self._bookmark is not None
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        video_caption = QLabel("视频", card)
        video_caption.setObjectName("bmCaption")
        grid.addWidget(video_caption, 0, 0)
        time_caption = QLabel("时间点", card)
        time_caption.setObjectName("bmCaption")
        grid.addWidget(time_caption, 0, 1)

        self.video_combo = QComboBox(card)
        self.video_combo.setToolTip("选择书签所属的视频")
        # 视频项带完整文件名，默认策略会按最长项撑出上千像素；改为按最小内容长度取宽，
        # 并让布局忽略其 sizeHint，宽度完全交给网格列分配（长文本自动裁切 + 悬停看全名）。
        self.video_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.video_combo.setMinimumContentsLength(14)
        self.video_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.video_combo.setMinimumWidth(180)
        self._fill_catalog(editing)
        self.video_combo.currentIndexChanged.connect(self._on_catalog_changed)
        grid.addWidget(self.video_combo, 1, 0)

        self.time_edit = QLineEdit(card)
        self.time_edit.setFixedWidth(132)
        self.time_edit.setPlaceholderText("MM:SS / H:MM:SS")
        self.time_edit.setProperty("mono", True)
        self.time_edit.setToolTip("跳转时间点，例如 01:23 或 1:02:03")
        if editing:
            self.time_edit.setText(bm_mod.format_time(self._bookmark.get("position_ms")))
        else:
            self.time_edit.setText(bm_mod.format_time(self._fixed["position_ms"]))
        grid.addWidget(self.time_edit, 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 0)
        layout.addLayout(grid)

        time_hint = QLabel("时间点格式：MM:SS 或 H:MM:SS（例如 01:23、1:02:03）", card)
        time_hint.setObjectName("bmCaption")
        layout.addWidget(time_hint)

        group_row = QHBoxLayout()
        group_row.setContentsMargins(0, 0, 0, 0)
        group_row.setSpacing(8)
        group_caption = QLabel("书签分组", card)
        group_caption.setObjectName("bmCaption")
        group_row.addWidget(group_caption, 0)
        self.group_combo = QComboBox(card)
        self.group_combo.setMinimumWidth(168)
        self.group_combo.setMaximumWidth(240)
        self.group_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.group_combo.setMinimumContentsLength(8)
        self.group_combo.setToolTip("把书签归入自定义分组，用于「书签管理」按分组浏览；可不选")
        self._fill_group_combo(
            (self._bookmark.get("group") if editing and self._bookmark else "") or self._default_group
        )
        group_row.addWidget(self.group_combo, 0)
        self.new_group_btn = QPushButton("＋ 新建分组", card)
        self.new_group_btn.setObjectName("bmSmallBtn")
        self.new_group_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_group_btn.setToolTip("创建新的书签分组，创建后自动选中")
        self.new_group_btn.clicked.connect(self._open_new_group_dialog)
        group_row.addWidget(self.new_group_btn, 0)
        group_hint = QLabel("可选，用于按分组浏览书签", card)
        group_hint.setObjectName("bmCardAux")
        group_row.addWidget(group_hint, 0)
        group_row.addStretch(1)
        layout.addLayout(group_row)

    def _fill_group_combo(self, selected: object) -> None:
        if self.group_combo is None:
            return
        target = str(selected or "")
        self.group_combo.blockSignals(True)
        try:
            self.group_combo.clear()
            self.group_combo.addItem(bm_mod.UNGROUPED_GROUP, "")
            for group in self.store.groups():
                name = str(group["name"])
                self.group_combo.addItem(f"{name}（{group['count']}）", name)
            index = self.group_combo.findData(target) if target else 0
            if index < 0:
                index = 0
            self.group_combo.setCurrentIndex(index)
        finally:
            self.group_combo.blockSignals(False)

    def _open_new_group_dialog(self) -> None:
        dialog = GroupNameDialog(self.store, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_group:
            return
        name = str(dialog.result_group["name"])
        self._fill_group_combo(name)

    # ---- 自适应高度 ----

    def _fit_to_screen(self) -> None:
        screen = QApplication.primaryScreen()
        geometry = screen.availableGeometry() if screen is not None else None
        avail_w = geometry.width() if geometry is not None else 1280
        avail_h = geometry.height() if geometry is not None else 900
        min_width = min(720, max(560, avail_w - 120))
        width = min(760, max(min_width, avail_w - 96))
        if self.minimumWidth() != min_width:
            self.setMinimumWidth(min_width)
        self.resize(width, 620)
        # 标签折行容器在弹窗未显示时拿不到真实宽度，先按目标窗口宽度的估算值排一遍，
        # 让主体高度计算与显示后的实际排版一致（否则底部卡片会被裁切）。
        flow_width = max(180, width - 180)
        for flow in self._body.findChildren(TagFlowWidget):
            flow.prepare_width(flow_width)
        self.layout().activate()
        body_height = self._body.sizeHint().height()
        header_height = self.header_widget.sizeHint().height()
        preferred = 16 + 14 + header_height + 12 + body_height + 12 + 36 + 4
        max_height = max(420, avail_h - 72)
        self.resize(width, max(420, min(preferred, max_height, 900)))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if not self._sized:
            self._sized = True
            QTimer.singleShot(0, self._fit_to_screen)

    # ---- 视频目录 ----

    def _fill_catalog(self, editing: bool) -> None:
        assert self.video_combo is not None and self._catalog is not None
        catalog = list(self._catalog)
        target_key = ""
        if editing and self._bookmark is not None:
            target_key = bm_mod.video_key(self._bookmark.get("video_path"))
        elif not editing and self._fixed["video_path"]:
            target_key = bm_mod.video_key(self._fixed["video_path"])
        keys = [bm_mod.video_key(entry.get("path")) for entry in catalog]
        if target_key and target_key not in keys:
            if editing and self._bookmark is not None:
                source = self._bookmark
                synthetic = {
                    "path": str(source.get("video_path") or ""),
                    "anime": source.get("anime") or "",
                    "season": source.get("season") or "",
                    "season_index": source.get("season_index") or 0,
                    "episode": source.get("episode") or "",
                    "work_id": source.get("work_id") or "",
                    "name": "",
                }
            else:
                synthetic = {
                    "path": self._fixed["video_path"],
                    "anime": self._fixed["anime"],
                    "season": self._fixed["season"],
                    "season_index": self._fixed["season_index"],
                    "episode": self._fixed["episode"],
                    "work_id": self._fixed["work_id"],
                    "name": "",
                }
            catalog.append(synthetic)
            keys.append(target_key)
        self._catalog = catalog
        self.video_combo.blockSignals(True)
        self.video_combo.clear()
        for index, entry in enumerate(catalog):
            self.video_combo.addItem(_catalog_label(entry), index)
            self.video_combo.setItemData(
                index,
                str(entry.get("path") or ""),
                Qt.ItemDataRole.ToolTipRole,
            )
        if target_key and target_key in keys:
            self.video_combo.setCurrentIndex(keys.index(target_key))
        else:
            self.video_combo.setCurrentIndex(0 if catalog else -1)
        self.video_combo.blockSignals(False)

    def _current_entry(self) -> dict:
        if self._manager_mode and self._catalog:
            index = self.video_combo.currentIndex() if self.video_combo else 0
            if 0 <= index < len(self._catalog):
                return self._catalog[index]
        return {}

    def _on_catalog_changed(self, index: int) -> None:
        entry = self._current_entry()
        if self._manager_mode and self._fixed["video_path"]:
            # 管理器新增模式初始定位到播放器 / 外部建议的视频
            self._catalog_index = index if index >= 0 else 0
        if entry:
            self._fixed = {
                "video_path": str(entry.get("path") or ""),
                "position_ms": self._fixed["position_ms"],
                "anime": str(entry.get("anime") or "").strip(),
                "season": str(entry.get("season") or "").strip(),
                "season_index": int(entry.get("season_index") or 0),
                "episode": str(entry.get("episode") or "").strip(),
                "work_id": str(entry.get("work_id") or "").strip(),
            }

    # ---- 提交 ----

    def _show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def _submit(self) -> None:
        tags = self.tag_picker.selected_tags()
        if not tags:
            self._show_error("请至少选择一个标签（可点「＋ 新建标签」创建自定义标签）。")
            return
        note = self.note_edit.toPlainText().strip()
        meta = dict(self._fixed)
        group = ""
        if self._manager_mode:
            entry = self._current_entry()
            if not entry:
                self._show_error("请选择书签所属的视频。")
                return
            if self.time_edit is not None:
                position = bm_mod.parse_time_text(self.time_edit.text())
                if position is None:
                    self._show_error(
                        "时间点格式无效，请填写 MM:SS 或 H:MM:SS（例如 01:23 或 1:02:03）。"
                    )
                    return
            else:
                position = int(meta.get("position_ms") or 0)
            group = str(self.group_combo.currentData() or "") if self.group_combo else ""
            meta.update(
                {
                    "video_path": str(entry.get("path") or ""),
                    "position_ms": position,
                    "anime": str(entry.get("anime") or "").strip(),
                    "season": str(entry.get("season") or "").strip(),
                    "season_index": int(entry.get("season_index") or 0),
                    "episode": str(entry.get("episode") or "").strip(),
                    "work_id": str(entry.get("work_id") or "").strip(),
                }
            )
        try:
            if self._bookmark is not None:
                extra = {"group": group} if self._manager_mode else {}
                saved = self.store.update_bookmark(
                    self._bookmark.get("id") or 0,
                    tags=tags,
                    note=note,
                    position_ms=int(meta.get("position_ms") or 0),
                    video_path=str(meta.get("video_path") or ""),
                    anime=meta.get("anime") or "",
                    season=meta.get("season") or "",
                    season_index=int(meta.get("season_index") or 0),
                    episode=meta.get("episode") or "",
                    work_id=meta.get("work_id") or "",
                    **extra,
                )
            else:
                saved = self.store.add_bookmark(
                    meta.get("video_path") or "",
                    int(meta.get("position_ms") or 0),
                    tags,
                    note,
                    anime=meta.get("anime") or "",
                    season=meta.get("season") or "",
                    season_index=int(meta.get("season_index") or 0),
                    episode=meta.get("episode") or "",
                    work_id=meta.get("work_id") or "",
                    group=group,
                )
        except (ValueError, KeyError) as exc:
            self._show_error(str(exc))
            return
        self.result_bookmark = self.store.decorate(saved)
        self.accept()


# ------------------------------------------------------------------ 书签分组管理


class GroupNameDialog(QDialog):
    """新建 / 重命名书签分组：名称非空、唯一、不能使用保留名「未分组」。"""

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
        *,
        initial_name: str = "",
        rename_from: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.rename_from = str(rename_from or "")
        self.result_group: dict | None = None
        editing = bool(self.rename_from)
        title = "重命名分组" if editing else "新建分组"
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                title,
                "分组用于在「书签管理」中按主题归类书签；名称不能与已有分组重复。"
                if not editing
                else "修改分组名称会同步更新该分组下的全部书签。",
                dialog=True,
            )
        )

        panel = QFrame(self)
        panel.setObjectName("optionPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(12, 10, 12, 12)
        panel_layout.setSpacing(6)
        caption = QLabel("分组名称", panel)
        caption.setProperty("role", "hint")
        panel_layout.addWidget(caption)
        self.name_edit = QLineEdit(panel)
        self.name_edit.setPlaceholderText("例如「名场面」「待重温」「推荐给朋友」")
        self.name_edit.setMaxLength(bm_mod.GROUP_NAME_MAX)
        self.name_edit.setText(initial_name)
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.textChanged.connect(self._refresh_state)
        panel_layout.addWidget(self.name_edit)
        root.addWidget(panel)

        self.error_label = QLabel("", self)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(
            f"color: {theme.qc('ERROR_INK').name()}; font-size: 12px;"
        )
        self.error_label.hide()
        root.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("保存分组" if editing else "创建分组", self)
        self.save_btn.setDefault(True)
        set_variant(self.save_btn, "primary")
        self.save_btn.clicked.connect(self._submit)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.save_btn)
        root.addLayout(buttons)

        self._refresh_state()
        self.name_edit.setFocus()

    def _refresh_state(self) -> None:
        raw = self.name_edit.text()
        name = bm_mod.clean_tag_name(raw)
        message = ""
        if not name:
            message = ""
        else:
            try:
                self.store._validate_group_name(name, exclude=self.rename_from)
            except ValueError as exc:
                message = str(exc)
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))
        self.save_btn.setEnabled(bool(name) and not message)

    def _submit(self) -> None:
        try:
            if self.rename_from:
                self.result_group = self.store.rename_group(
                    self.rename_from, self.name_edit.text()
                )
            else:
                self.result_group = self.store.create_group(self.name_edit.text())
        except ValueError as exc:
            self.error_label.setText(str(exc))
            self.error_label.setVisible(True)
            return
        self.accept()


class GroupManagerDialog(QDialog):
    """书签分组管理：创建、重命名、删除自定义分组，并显示各分组书签数量。"""

    changed = Signal()

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("书签分组")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setMinimumHeight(460)
        self._apply_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                "书签分组",
                "创建、重命名或删除自定义分组；删除分组不会删除书签，其中的书签会回到「未分组」。",
                dialog=True,
            )
        )

        create_card = QFrame(self)
        create_card.setObjectName("bmCard")
        create_layout = QVBoxLayout(create_card)
        create_layout.setContentsMargins(12, 10, 12, 10)
        create_layout.setSpacing(6)
        create_row = QHBoxLayout()
        create_row.setContentsMargins(0, 0, 0, 0)
        create_row.setSpacing(8)
        self.name_edit = QLineEdit(create_card)
        self.name_edit.setPlaceholderText("输入新分组名称，例如「名场面」「待重温」")
        self.name_edit.setMaxLength(bm_mod.GROUP_NAME_MAX)
        self.name_edit.setClearButtonEnabled(True)
        self.name_edit.returnPressed.connect(lambda: self._create_from_edit())
        self.name_edit.textChanged.connect(lambda _text: self.error_label.hide())
        create_row.addWidget(self.name_edit, 1)
        self.create_btn = QPushButton("创建分组", create_card)
        self.create_btn.setObjectName("bmSmallBtn")
        self.create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.create_btn.clicked.connect(lambda: self._create_from_edit())
        create_row.addWidget(self.create_btn, 0)
        create_layout.addLayout(create_row)
        self.error_label = QLabel("", create_card)
        self.error_label.setObjectName("bmErrorBox")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        create_layout.addWidget(self.error_label)
        root.addWidget(create_card)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self._list_host = QWidget()
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(6)
        self.scroll.setWidget(self._list_host)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)
        self.status_label = QLabel("", self)
        self.status_label.setProperty("role", "hint")
        footer.addWidget(self.status_label, 1)
        close_btn = QPushButton("关闭", self)
        close_btn.setMinimumWidth(84)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn, 0)
        root.addLayout(footer)

        self._rebuild()

    def _apply_style(self) -> None:
        red = theme.qc("ERROR_INK").name()
        self.setStyleSheet(
            f"""
QFrame#bmCard {{
    background: {theme.qc("PANEL").name()};
    border: 1px solid {theme.qc("CARD_LINE").name()};
    border-radius: 10px;
}}
QFrame#bmGroupItem {{
    background: {theme.qc("PANEL_2").name()};
    border: 1px solid {theme.qc("LINE").name()};
    border-radius: 8px;
}}
QFrame#bmGroupItem:hover {{ border-color: {theme.qc("LINE_2").name()}; }}
QLabel#bmGroupName {{ font-size: 13px; font-weight: 600; color: {theme.qc("TITLE").name()}; }}
QLabel#bmGroupCount {{ font-size: 11.5px; color: {theme.qc("MUTED_INK").name()}; }}
QPushButton#bmSmallBtn {{
    min-height: 26px; max-height: 26px; padding: 0 9px; font-size: 11.5px;
    border-radius: 6px;
}}
QLabel#bmErrorBox {{
    color: {red}; background: {_rgba(red, 0.10)};
    border: 1px solid {_rgba(red, 0.32)}; border-radius: 6px;
    padding: 5px 9px; font-size: 12px;
}}
QLabel#bmEmptyHint {{
    font-size: 12px; color: {theme.qc("HINT").name()}; padding: 18px 8px;
}}
"""
        )

    # ---- 数据与操作 ----

    def _rebuild(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        groups = self.store.groups()
        if not groups:
            empty = QLabel(
                "还没有书签分组。在上方输入名称创建第一个分组，再到书签的编辑窗口把书签归入分组。",
                self._list_host,
            )
            empty.setObjectName("bmEmptyHint")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            self._list_layout.addWidget(empty)
        else:
            for group in groups:
                self._list_layout.addWidget(self._group_row(group))
        self._list_layout.addStretch(1)
        stats = self.store.stats()
        self.status_label.setText(
            f"共 {len(groups)} 个分组 · {stats['bookmarks']} 个书签（未分组 {stats['ungrouped']} 个）"
        )

    def _group_row(self, group: dict) -> QFrame:
        row = QFrame(self._list_host)
        row.setObjectName("bmGroupItem")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 8, 10, 8)
        layout.setSpacing(8)
        name = str(group["name"])
        title = QLabel(name, row)
        title.setObjectName("bmGroupName")
        layout.addWidget(title, 0)
        count = QLabel(f"{group['count']} 个书签", row)
        count.setObjectName("bmGroupCount")
        layout.addWidget(count, 0)
        layout.addStretch(1)
        rename_btn = QPushButton("重命名", row)
        rename_btn.setObjectName("bmSmallBtn")
        rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rename_btn.setToolTip(f"重命名分组「{name}」")
        rename_btn.clicked.connect(lambda _checked=False, value=name: self.rename_group(value))
        layout.addWidget(rename_btn, 0)
        delete_btn = QPushButton("删除", row)
        delete_btn.setObjectName("bmSmallBtn")
        delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        delete_btn.setToolTip(f"删除分组「{name}」（书签回到未分组）")
        delete_btn.clicked.connect(
            lambda _checked=False, value=name: self.delete_group(value)
        )
        layout.addWidget(delete_btn, 0)
        return row

    def _show_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def _create_from_edit(self) -> None:
        self.create_group(self.name_edit.text())

    def create_group(self, name: object) -> dict | None:
        try:
            created = self.store.create_group(name)
        except ValueError as exc:
            self._show_error(str(exc))
            return None
        self._show_error("")
        self.name_edit.clear()
        self._rebuild()
        self.status_label.setText(f"已创建分组「{created['name']}」")
        self.changed.emit()
        return created

    def rename_group(self, name: str) -> bool:
        dialog = GroupNameDialog(self.store, self, initial_name=name, rename_from=name)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_group:
            return False
        self._rebuild()
        self.status_label.setText(f"已重命名分组为「{dialog.result_group['name']}」")
        self.changed.emit()
        return True

    def delete_group(self, name: str, *, confirm: bool = True) -> bool:
        group = self.store.find_group(name)
        if group is None:
            return False
        target = str(group["name"])
        count = int(group.get("count") or 0)
        if confirm:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("删除分组")
            box.setText(
                f"删除分组「{target}」？\n"
                + (
                    f"该分组下的 {count} 个书签不会被删除，会回到「{bm_mod.UNGROUPED_GROUP}」。"
                    if count
                    else "该分组下没有书签。"
                )
            )
            delete_btn = box.addButton("删除分组", QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()
            if box.clickedButton() is not delete_btn:
                return False
        self.store.delete_group(target)
        self._rebuild()
        self.status_label.setText(f"已删除分组「{target}」")
        self.changed.emit()
        return True


# ------------------------------------------------------------------ 标签管理


class TagPaletteDialog(QDialog):
    """标签管理窗口：新建 / 改色 / 删除标签，管理自定义标签与自定义标签分组。"""

    changed = Signal()

    def __init__(
        self,
        store: bm_mod.BookmarkStore,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("标签管理")
        self.setModal(True)
        self.setMinimumWidth(600)
        self.setMinimumHeight(560)
        self._apply_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(10)
        root.addWidget(
            page_header(
                "标签管理",
                "点击标签胶囊即可改色；可新建自定义标签（名称全局唯一、必须设置颜色），"
                "用胶囊尾部图标改组 / 删除。默认标签颜色保存在配置 bookmark_tag_colors，"
                "可单独或全部恢复默认。",
                dialog=True,
            )
        )

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setProperty("role", "hint")
        root.addWidget(self.status_label)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._host = QWidget()
        self._host_layout = QVBoxLayout(self._host)
        self._host_layout.setContentsMargins(0, 0, 6, 0)
        self._host_layout.setSpacing(10)
        self.scroll.setWidget(self._host)
        self.scroll.viewport().setAutoFillBackground(False)
        root.addWidget(self.scroll, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.new_tag_btn = QPushButton("＋ 新建标签", self)
        self.new_tag_btn.setToolTip("新建自定义标签：设置名称、显示颜色与所属标签分组")
        self.new_tag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_variant(self.new_tag_btn, "primary")
        self.new_tag_btn.clicked.connect(lambda _checked=False: self._create_tag())
        buttons.addWidget(self.new_tag_btn)
        self.new_group_btn = QPushButton("＋ 新建标签分组", self)
        self.new_group_btn.setToolTip("创建自定义标签分组，用于整理自定义标签")
        self.new_group_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_group_btn.clicked.connect(lambda _checked=False: self._create_group())
        buttons.addWidget(self.new_group_btn)
        self.reset_all_btn = QPushButton("全部恢复默认", self)
        self.reset_all_btn.setToolTip("清除全部默认标签颜色覆盖，回到内置默认配色")
        self.reset_all_btn.clicked.connect(self._reset_all)
        buttons.addWidget(self.reset_all_btn)
        buttons.addStretch(1)
        close_btn = QPushButton("关闭", self)
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(close_btn)
        root.addLayout(buttons)

        self._rebuild()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
QPushButton#bmMiniBtn {
    min-height: 22px; max-height: 22px; padding: 0 7px; font-size: 11px;
    border-radius: 5px;
}
"""
        )

    def _rebuild(self) -> None:
        while self._host_layout.count():
            item = self._host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

        tags_by_group: dict[str, list[dict]] = {}
        for tag in self.store.all_tags():
            tags_by_group.setdefault(str(tag["group"]), []).append(tag)
        custom_groups = {str(group["name"]) for group in self.store.tag_groups()}
        for group in self.store.tag_group_names():
            self._add_group(
                group,
                tags_by_group.get(group) or [],
                custom_group=group in custom_groups,
            )
        self._host_layout.addStretch(1)

    @staticmethod
    def _clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
            elif item.layout() is not None:
                TagPaletteDialog._clear_layout(item.layout())

    def _add_group(self, group: str, tags: list[dict], *, custom_group: bool) -> None:
        box = QFrame(self._host)
        box.setObjectName("optionPanel")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(10, 8, 10, 10)
        box_layout.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        title = QLabel(group, box)
        title.setProperty("role", "section")
        head.addWidget(title, 0)
        count_label = QLabel(f"{len(tags)} 个标签" if tags else "暂无标签", box)
        count_label.setProperty("role", "hint")
        head.addWidget(count_label, 0)
        head.addStretch(1)
        if custom_group:
            rename_btn = QPushButton("重命名", box)
            rename_btn.setObjectName("bmMiniBtn")
            rename_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rename_btn.setToolTip(f"重命名标签分组「{group}」")
            rename_btn.clicked.connect(
                lambda _checked=False, value=group: self._rename_group(value)
            )
            head.addWidget(rename_btn, 0)
            delete_btn = QPushButton("删除", box)
            delete_btn.setObjectName("bmMiniBtn")
            delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            delete_btn.setToolTip(f"删除标签分组「{group}」（组内标签回到「自定义」分组）")
            delete_btn.clicked.connect(
                lambda _checked=False, value=group: self._delete_group(value)
            )
            head.addWidget(delete_btn, 0)
        box_layout.addLayout(head)

        if not tags:
            if group == bm_mod.CUSTOM_GROUP:
                empty_text = "（暂无自定义标签）"
            elif custom_group:
                empty_text = "（暂无标签；新建标签时选择本分组，或把其他自定义标签「改组」过来）"
            else:
                empty_text = "（暂无标签）"
            empty = QLabel(empty_text, box)
            empty.setProperty("role", "hint")
            empty.setWordWrap(True)
            box_layout.addWidget(empty)
            self._host_layout.addWidget(box)
            return

        flow = TagFlowWidget(box, initial_width=520)
        for tag in tags:
            name = str(tag["name"])
            color = str(tag["color"])
            is_custom = not bool(tag.get("builtin"))
            tooltip = f"{name} · {color}（点击修改颜色）"
            if tag.get("overridden"):
                tooltip += f"\n内置默认色：{bm_mod.DEFAULT_TAG_COLORS.get(name, '')}"
            if is_custom:
                tooltip += f"\n所属标签分组：{group}\n尾部图标：改组 / 删除"
                pill = TagPill(name, color, flow, actions=True)
                pill.setToolTip(tooltip)
                pill.name_button.setToolTip(tooltip)
                pill.name_button.clicked.connect(
                    lambda _checked=False, n=name, c=color: self._edit_color(
                        n, c, is_custom=True
                    )
                )
                pill.move_button.clicked.connect(
                    lambda _checked=False, n=name, g=group: self._move_tag(n, g)
                )
                pill.delete_button.clicked.connect(
                    lambda _checked=False, n=name: self._delete_tag(n)
                )
                flow.add_chip(pill)
                continue
            ink = bm_mod.contrast_ink(color)
            chip = QPushButton(name, flow)
            chip.setIcon(tag_dot_icon(ink))
            chip.setIconSize(QSize(8, 8))
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            chip.setStyleSheet(tag_chip_style(color, selected=True, compact=True))
            chip.setToolTip(tooltip)
            chip.clicked.connect(
                lambda _checked=False, n=name, c=color: self._edit_color(
                    n, c, is_custom=False
                )
            )
            flow.add_chip(chip)
        box_layout.addWidget(flow)
        self._host_layout.addWidget(box)

    # ---- 新建标签 ----

    def _create_tag(self) -> bool:
        dialog = TagCreateDialog(self.store, self)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if not accepted or not dialog.created_tag:
            if dialog.groups_changed:
                self.status_label.setText("已新建标签分组；可再次点击「＋ 新建标签」时选用")
                self._rebuild()
                self.changed.emit()
            return False
        tag = dict(dialog.created_tag)
        name = str(tag.get("name") or "")
        group = str(tag.get("group") or bm_mod.CUSTOM_GROUP)
        self.status_label.setText(
            f"已新建自定义标签「{name}」，归入「{group}」分组；点击胶囊可修改颜色"
        )
        self._rebuild()
        self.changed.emit()
        return True

    # ---- 标签颜色与删除 ----

    def _edit_color(self, name: str, current: str, *, is_custom: bool) -> None:
        is_default = name in bm_mod.DEFAULT_TAG_COLORS
        allow_reset = is_default and (
            bm_mod.DEFAULT_TAG_COLORS.get(name) or ""
        ) != current
        dialog = ColorChoiceDialog(
            f"修改「{name}」颜色", current, self, allow_reset=allow_reset
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            if dialog.reset_requested:
                self.store.reset_default_tag_color(name)
                self.status_label.setText(f"已恢复「{name}」的内置默认颜色")
            elif is_custom:
                self.store.set_custom_tag_color(name, dialog.selected_color())
                self.status_label.setText(f"已更新自定义标签「{name}」颜色")
            else:
                color = self.store.set_default_tag_color(name, dialog.selected_color())
                self.status_label.setText(f"已更新默认标签「{name}」颜色为 {color}")
        except ValueError as exc:
            self.status_label.setText(str(exc))
            return
        self._rebuild()
        self.changed.emit()

    def _delete_tag(self, name: str) -> None:
        try:
            self.store.delete_custom_tag(name)
        except ValueError as exc:
            self.status_label.setText(str(exc))
            return
        self.status_label.setText(f"已删除自定义标签「{name}」")
        self._rebuild()
        self.changed.emit()

    # ---- 标签分组 ----

    def _create_group(self) -> bool:
        dialog = TagGroupNameDialog(self.store, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_group:
            return False
        created = str(dialog.result_group["name"])
        self.status_label.setText(
            f"已创建标签分组「{created}」，可在自定义标签胶囊尾部的改组图标里选用"
        )
        self._rebuild()
        self.changed.emit()
        return True

    def _rename_group(self, group: str) -> bool:
        dialog = TagGroupNameDialog(
            self.store, self, initial_name=group, rename_from=group
        )
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_group:
            return False
        new_name = str(dialog.result_group["name"])
        self.status_label.setText(f"已把标签分组「{group}」重命名为「{new_name}」")
        self._rebuild()
        self.changed.emit()
        return True

    def _delete_group(self, group: str, *, confirm: bool = True) -> bool:
        target = self.store.find_tag_group(group)
        if target is None:
            return False
        name = str(target["name"])
        count = int(target.get("count") or 0)
        if confirm:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("删除标签分组")
            box.setText(
                f"删除标签分组「{name}」？\n"
                + (
                    f"该分组下的 {count} 个自定义标签不会被删除，会回到「{bm_mod.CUSTOM_GROUP}」分组。"
                    if count
                    else "该分组下没有标签。"
                )
            )
            delete_btn = box.addButton("删除分组", QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()
            if box.clickedButton() is not delete_btn:
                return False
        try:
            self.store.delete_tag_group(name)
        except ValueError as exc:
            self.status_label.setText(str(exc))
            return False
        self.status_label.setText(
            f"已删除标签分组「{name}」，组内标签回到「{bm_mod.CUSTOM_GROUP}」分组"
        )
        self._rebuild()
        self.changed.emit()
        return True

    def _move_tag(self, name: str, current_group: str) -> bool:
        dialog = TagGroupMoveDialog(self.store, name, self, current_group=current_group)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        target = str(dialog.result_group or "")
        label = target or bm_mod.CUSTOM_GROUP
        self.status_label.setText(f"已把自定义标签「{name}」移到「{label}」分组")
        self._rebuild()
        self.changed.emit()
        return True

    def _reset_all(self) -> None:
        self.store.reset_default_tag_colors()
        self.status_label.setText("已全部恢复内置默认配色")
        self._rebuild()
        self.changed.emit()
