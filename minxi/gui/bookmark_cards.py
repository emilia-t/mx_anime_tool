"""书签管理页的竖向票根卡片与瀑布流容器（方案 A · 票根卡）。

卡片只负责呈现与发信号；数据仍来自 ``core.bookmarks``。
瀑布流按「当前最矮列」分配卡片，宽度变化时自动重排（4 / 3 / 2 / 1 列）。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import bookmarks as bm_mod
from . import theme
from .widgets import set_variant


def _rgba(color: str, alpha: float) -> str:
    c = theme.to_qcolor(color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


class FlowLayout(QLayout):
    """自动换行的横向布局，用于标签胶囊（标签数量不定，避免溢出卡片）。"""

    def __init__(self, parent: QWidget | None = None, hspace: int = 5, vspace: int = 5) -> None:
        super().__init__(parent)
        self._items: list = []
        self._hspace = hspace
        self._vspace = vspace
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 - Qt 命名
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 - Qt 命名
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802 - Qt 命名
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802 - Qt 命名
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt 命名
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt 命名
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt 命名
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt 命名
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        x = rect.x() + margins.left()
        y = rect.y() + margins.top()
        right = rect.right() - margins.right()
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._hspace
            if next_x - self._hspace > right and line_height > 0:
                x = rect.x() + margins.left()
                y = y + line_height + self._vspace
                next_x = x + hint.width() + self._hspace
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height + margins.bottom() - rect.y()


class TicketPerf(QWidget):
    """票根中部的虚线撕口：两侧各有一个半圆缺口。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(18)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        y = self.height() / 2.0
        pen = QPen(theme.qc("LINE_2"))
        pen.setWidthF(1.2)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawLine(QPointF(0, y), QPointF(self.width(), y))
        radius = 8.0
        painter.setPen(QPen(theme.qc("CARD_LINE"), 1))
        painter.setBrush(theme.qc("BG"))
        painter.drawEllipse(QPointF(0, y), radius, radius)
        painter.drawEllipse(QPointF(self.width(), y), radius, radius)


class TicketBand(QWidget):
    """票根顶部主色条：按卡片外圆角裁出真正的圆角，不再被 6px 高度压成直角。"""

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = theme.to_qcolor(color)
        self.setFixedHeight(6)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        path = QPainterPath()
        # 用较高的圆角矩形再被 6px 控件裁剪，得到半径 13 的顶部圆角弧线
        path.addRoundedRect(QRectF(0.0, 0.0, float(self.width()), 48.0), 13.0, 13.0)
        painter.drawPath(path)


class BookmarkCard(QFrame):
    """一张竖向票根卡：主色色条 + 超大时间码 + 齿孔 + 撕票联（分组 / 时间 / 操作）。"""

    clicked = Signal(int)
    double_clicked = Signal(int)
    edit_requested = Signal(int)
    delete_requested = Signal(int)
    jump_requested = Signal(int)

    def __init__(
        self,
        bookmark: dict,
        parent: QWidget | None = None,
        *,
        show_anime: bool = False,
        show_group: bool = False,
    ) -> None:
        super().__init__(parent)
        raw_id = bookmark.get("id")
        self.bookmark_id = (
            int(raw_id)
            if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0
            else 0
        )
        self.bookmark = bookmark
        self._selected = False
        self.setObjectName("bmTicket")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        primary_color = str(bookmark.get("primary_color") or bm_mod.DEFAULT_TAG_COLOR)
        ink = str(bookmark.get("primary_ink") or bm_mod.contrast_ink(primary_color))
        anime_text = str(bookmark.get("anime") or "未分类动漫")
        group_text = str(bookmark.get("group") or "").strip()
        season_text = str(bookmark.get("season") or "未分季")
        episode_text = str(bookmark.get("episode") or "未命名集")
        clock_text = str(
            bookmark.get("clock_text")
            or bm_mod.format_clock(bookmark.get("position_ms"))
        )
        note_text = str(bookmark.get("note") or "").strip()

        self.setToolTip(
            "\n".join(
                [
                    f"{anime_text} · {season_text} · {episode_text} · {clock_text}",
                    "标签：" + (" / ".join(bookmark.get("tags") or []) or "无"),
                    *([f"分组：{group_text}"] if group_text else []),
                    *(["备注：" + note_text] if note_text else []),
                    str(bookmark.get("video_path") or ""),
                    "双击一键跳转播放",
                ]
            )
        )

        panel = theme.qc("PANEL").name()
        card_line = theme.qc("CARD_LINE").name()
        text = theme.qc("TEXT").name()
        text2 = theme.qc("TEXT_2").name()
        muted = theme.qc("MUTED").name()
        muted_ink = theme.qc("MUTED_INK").name()
        faint = theme.qc("FAINT").name()
        teal = theme.qc("TEAL").name()
        raised = theme.qc("RAISED").name()

        self.setStyleSheet(
            f"""
QFrame#bmTicket {{
    background: {panel};
    border: 1px solid {card_line};
    border-radius: 14px;
}}
QFrame#bmTicket:hover {{ border-color: {primary_color}; }}
QFrame#bmTicket[selected="true"] {{ border: 1px solid {teal}; background: {raised}; }}
QFrame#bmTkStub {{
    background: {_rgba(primary_color, 0.13)}; border: none;
    border-bottom-left-radius: 13px; border-bottom-right-radius: 13px;
}}
QLabel#bmTkKind {{ font-size: 10px; font-weight: 700; color: {text2}; }}
QLabel#bmTkNo {{
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 9px; color: {faint};
}}
QLabel#bmTkAnime {{ font-size: 15px; font-weight: 600; color: {text}; }}
QLabel#bmTkMeta {{ font-size: 12px; color: {muted}; }}
QLabel#bmTkTime {{
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 31px; font-weight: 700; color: {text};
}}
QLabel#bmTkPlay {{
    background: {primary_color}; color: {ink};
    border-radius: 13px; font-size: 10px;
}}
QLabel#bmTkNote {{ font-size: 12.5px; color: {text2}; }}
QLabel#bmTkNoteEmpty {{ font-size: 11.5px; color: {faint}; }}
QLabel#bmTkGroup {{ font-size: 11px; font-weight: 600; color: {text2}; }}
QLabel#bmTkDate {{
    font-family: "Cascadia Mono", Consolas, "Courier New";
    font-size: 10px; color: {muted};
}}
QLabel#bmTagEmpty {{ font-size: 11.5px; color: {muted_ink}; }}
QPushButton[compact="true"] {{
    min-height: 24px; max-height: 24px; padding: 0 8px; font-size: 11.5px;
}}
"""
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        band = TicketBand(primary_color, self)
        root.addWidget(band)

        body = QWidget(self)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 11, 16, 15)
        body_layout.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        kind = QLabel("标准书签", body)
        kind.setObjectName("bmTkKind")
        kind.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        head.addWidget(kind, 0)
        self._number_full = f"NO.{self.bookmark_id:03d}"
        number = QLabel(self._number_full, body)
        number.setObjectName("bmTkNo")
        number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        number.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        number.setToolTip(f"书签 ID：{bookmark.get('id')}")
        self._number_label = number
        head.addWidget(number, 1)
        body_layout.addLayout(head)
        body_layout.addSpacing(7)

        title_text = anime_text if len(anime_text) <= 34 else anime_text[:33] + "…"
        anime = QLabel(f"《{title_text}》", body)
        anime.setObjectName("bmTkAnime")
        anime.setWordWrap(True)
        anime.setToolTip(anime_text)
        body_layout.addWidget(anime)
        body_layout.addSpacing(2)

        meta = QLabel(f"{season_text} · {episode_text}", body)
        meta.setObjectName("bmTkMeta")
        body_layout.addWidget(meta)
        body_layout.addSpacing(11)

        time_row = QHBoxLayout()
        time_row.setContentsMargins(0, 0, 0, 0)
        time_row.setSpacing(9)
        play = QLabel("▶", body)
        play.setObjectName("bmTkPlay")
        play.setFixedSize(27, 27)
        play.setAlignment(Qt.AlignmentFlag.AlignCenter)
        play.setFont(theme.ui_font(10, 700))
        time_row.addWidget(play, 0)
        clock = QLabel(clock_text, body)
        clock.setObjectName("bmTkTime")
        clock.setToolTip("书签时间点")
        time_row.addWidget(clock, 0)
        time_row.addStretch(1)
        body_layout.addLayout(time_row)
        body_layout.addSpacing(12)

        tag_items = bookmark.get("tag_items") or []
        if tag_items:
            tag_host = QWidget(body)
            tag_flow = FlowLayout(tag_host, hspace=5, vspace=5)
            for item in tag_items:
                name = str(item.get("name") or "")
                color = str(item.get("color") or bm_mod.DEFAULT_TAG_COLOR)
                chip_ink = str(item.get("ink") or bm_mod.contrast_ink(color))
                prefix = "★ " if item.get("primary") else ""
                chip_text = f"{prefix}{name}"
                chip = QLabel(chip_text, tag_host)
                chip.setObjectName("bmTagChip")
                chip.setFont(theme.ui_font(10, 700))
                width = chip.fontMetrics().horizontalAdvance(chip_text) + 18
                chip.setFixedSize(width, 21)
                chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
                chip.setStyleSheet(
                    f"QLabel#bmTagChip {{ background: {color}; color: {chip_ink}; border-radius: 7px; }}"
                )
                chip.setToolTip("主标签（进度条刻度颜色）" if item.get("primary") else name)
                tag_flow.addWidget(chip)
            body_layout.addWidget(tag_host)
        else:
            empty = QLabel("无标签", body)
            empty.setObjectName("bmTagEmpty")
            body_layout.addWidget(empty)

        body_layout.addSpacing(10)
        if note_text:
            if len(note_text) > 58:
                note_text = note_text[:57] + "…"
            note = QLabel(note_text, body)
            note.setObjectName("bmTkNote")
            note.setWordWrap(True)
            note.setToolTip(str(bookmark.get("note") or ""))
            body_layout.addWidget(note)
        else:
            note = QLabel("（无备注）", body)
            note.setObjectName("bmTkNoteEmpty")
            body_layout.addWidget(note)
        root.addWidget(body)

        root.addWidget(TicketPerf(self))

        stub = QFrame(self)
        stub.setObjectName("bmTkStub")
        stub.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        stub_layout = QVBoxLayout(stub)
        stub_layout.setContentsMargins(16, 11, 16, 13)
        stub_layout.setSpacing(9)

        stub_row = QHBoxLayout()
        stub_row.setContentsMargins(0, 0, 0, 0)
        stub_row.setSpacing(8)
        self._group_full = f"分组 · {group_text}" if group_text else "未分组"
        group_label = QLabel(self._group_full, stub)
        group_label.setObjectName("bmTkGroup")
        group_label.setToolTip(f"所属书签分组：{group_text}" if group_text else "尚未归入书签分组")
        group_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._group_label = group_label
        stub_row.addWidget(group_label, 1)
        date_text = self._created_text(bookmark)
        date_label = QLabel(f"{date_text} 添加" if date_text else "", stub)
        date_label.setObjectName("bmTkDate")
        date_label.setToolTip("书签添加时间（排序依据）")
        stub_row.addWidget(date_label, 0)
        stub_layout.addLayout(stub_row)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.jump_btn = self._action_button("跳转", "一键跳转到该视频的时间点播放", "primary")
        self.jump_btn.clicked.connect(lambda: self.jump_requested.emit(self.bookmark_id))
        self.edit_btn = self._action_button("编辑", "编辑书签的标签、主标签、分组与备注")
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.bookmark_id))
        self.delete_btn = self._action_button("删除", "删除该书签", "danger")
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.bookmark_id))
        actions.addWidget(self.jump_btn, 0)
        actions.addWidget(self.edit_btn, 0)
        actions.addWidget(self.delete_btn, 0)
        actions.addStretch(1)
        stub_layout.addLayout(actions)
        root.addWidget(stub)

    @staticmethod
    def _created_text(bookmark: dict) -> str:
        try:
            stamp = float(bookmark.get("created_at") or 0.0)
        except (TypeError, ValueError):
            stamp = 0.0
        if stamp <= 0:
            return ""
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(stamp))
        except (OverflowError, OSError, ValueError):
            return ""

    def _action_button(self, text: str, tip: str, variant: str = "") -> QPushButton:
        button = QPushButton(text, self)
        button.setProperty("compact", True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setToolTip(tip)
        if variant:
            set_variant(button, variant)
        return button

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt 命名
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt 命名
        layout = self.layout()
        if layout is not None:
            height = layout.heightForWidth(width)
            if height > 0:
                return height
        return self.sizeHint().height()

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        if selected == self._selected:
            return
        self._selected = selected
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._refresh_number()
        self._refresh_group()

    def _refresh_group(self) -> None:
        label = self._group_label
        width = label.width()
        if width <= 0:
            label.setText(self._group_full)
            return
        metrics = label.fontMetrics()
        if metrics.horizontalAdvance(self._group_full) <= width:
            label.setText(self._group_full)
            return
        label.setText(
            metrics.elidedText(self._group_full, Qt.TextElideMode.ElideRight, width)
        )

    def _refresh_number(self) -> None:
        label = self._number_label
        width = label.width()
        if width <= 0:
            label.setText(self._number_full)
            return
        metrics = label.fontMetrics()
        if metrics.horizontalAdvance(self._number_full) <= width:
            label.setText(self._number_full)
            return
        label.setText(
            metrics.elidedText(self._number_full, Qt.TextElideMode.ElideMiddle, width)
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.bookmark_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.bookmark_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


# 旧名称保留：外部若仍 import BookmarkRow 不至于断开
BookmarkRow = BookmarkCard


class BookmarkWaterfall(QWidget):
    """竖向瀑布流容器：按「当前最矮列」依次分配卡片，保持从左到右、从上到下的顺序。"""

    background_clicked = Signal()
    GAP = 14
    MIN_CARD_WIDTH = 220
    MAX_CARD_WIDTH = 300
    MAX_COLUMNS = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bmWaterfall")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._cards: list[BookmarkCard] = []
        self._cols = 0
        self._last_width = 0

    def cards(self) -> list[BookmarkCard]:
        return list(self._cards)

    @staticmethod
    def column_count(width: int) -> int:
        """按最小卡宽 220px 推算可放列数：全屏最多 5 列，窄窗口自动减少。"""
        cols = (max(1, width) + BookmarkWaterfall.GAP) // (
            BookmarkWaterfall.MIN_CARD_WIDTH + BookmarkWaterfall.GAP
        )
        return max(1, min(BookmarkWaterfall.MAX_COLUMNS, cols))

    def set_cards(self, cards: list[BookmarkCard]) -> None:
        self._cards = list(cards)
        for card in self._cards:
            card.setParent(self)
        self._relayout()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.background_clicked.emit()
        super().mousePressEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if not self._cards:
            return
        width = max(1, self.width())
        cols = max(1, self.column_count(width))
        if cols != self._cols or abs(width - self._last_width) > 2:
            self._relayout()

    def _relayout(self) -> None:
        if not self._cards:
            self._cols = 0
            self._last_width = self.width()
            self.setFixedHeight(0)
            return
        width = max(1, self.width())
        self._last_width = width
        cols = max(1, self.column_count(width))
        gap = self.GAP
        natural = max(1, (width - gap * (cols - 1)) // cols)
        # 自适应列宽：随窗口变宽而变宽（220–300px）；到上限后整组居中
        col_width = max(
            self.MIN_CARD_WIDTH, min(self.MAX_CARD_WIDTH, natural)
        )
        used_width = cols * col_width + gap * (cols - 1)
        offset_x = max(0, (width - used_width) // 2)
        heights = [0] * cols
        for card in self._cards:
            card.setFixedWidth(col_width)
            card.ensurePolished()
            height = -1
            if card.hasHeightForWidth():
                height = card.heightForWidth(col_width)
            if height <= 0:
                height = card.sizeHint().height()
            index = 0
            for j in range(1, cols):
                if heights[j] < heights[index]:
                    index = j
            x = offset_x + index * (col_width + gap)
            card.setGeometry(x, heights[index], col_width, height)
            card.show()
            heights[index] += height + gap
        self._cols = cols
        total = max(heights) - gap if heights else 0
        self.setFixedHeight(max(1, total))
