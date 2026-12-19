"""文件批量重命名AI：加文件 / 加目录 → 勾类型 → 写一句需求 → AI 起名 → 预览 → 执行。

界面上刻意把「AI 需求分析」和「执行重命名」拆成两个按钮：分析只花一次模型调用、
不动硬盘，能先看清每个文件会改成什么、哪些名字不能用；确认无误再落盘。

目录不是改名的对象，而是「这些文件都算进来」的容器——加目录后立刻展开出文件清单
（按「含子目录」决定递归深度，跳过隐藏文件），紧接着把扫到的**文件类型**列成一行
勾选框：只有勾选的类型会改名，也只有勾选的类型会被提交给模型，常见配置文件默认不勾。
列表里仍按一行目录保存，删掉一行就等于把整批文件移出计划。
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPalette, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import airename, config as config_mod, llm
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import page_header, set_variant

HISTORY_LIMIT = 30
PREVIEW_ROWS = 500
TYPE_ITEM_HEIGHT = 22

# 名称列上挂「差异片段」的自定义数据角色；没挂就是普通文字
DIFF_ROLE = Qt.UserRole + 1

_ELLIPSIS = "…"


class _Row(QWidget):
    """列表里的一行：左边文字，右边删除按钮。点击整行会发 clicked。"""

    clicked = Signal()

    def __init__(self, text: str, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 2, 0)
        layout.setSpacing(6)

        self.label = QLabel(text, self)
        self.label.setToolTip(tooltip)
        self.label.setToolTipDuration(12000)
        # 尺寸由行决定，文字超宽就省略，避免长文件名把删除按钮挤出去
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        # 让点击落到行本身，而不是被 QLabel 吃掉
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.label, 1)

        self.remove_btn = QToolButton(self)
        self.remove_btn.setText("✕")
        self.remove_btn.setAutoRaise(True)
        self.remove_btn.setCursor(Qt.PointingHandCursor)
        self.remove_btn.setToolTip("从列表移除（不会动硬盘上的文件）")
        self.remove_btn.setFixedSize(QSize(22, 22))
        layout.addWidget(self.remove_btn, 0)

    def _elide(self) -> None:
        width = max(24, self.label.width() - 8)
        self.label.setText(
            self.label.fontMetrics().elidedText(self._text, Qt.ElideMiddle, width)
        )

    def resizeEvent(self, event):  # noqa: N802 - Qt 命名
        self._elide()
        super().resizeEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _NameDiffDelegate(QStyledItemDelegate):
    """名称列：差异片段换背景色与字色，相同部分沿用普通字色。

    差异片段挂在 ``DIFF_ROLE``（``[(种类, 文本)]``）。整段超宽时做中间省略，
    左边的、右边的片段仍各自上色，所以改在名字尾部也看得见。
    """

    def paint(self, painter, option, index):  # noqa: N802 - Qt 命名
        segments = index.data(DIFF_ROLE)
        if not segments:
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""  # 背景 / 选中态交给样式，文字自己上色
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
        text_rect = rect.adjusted(4, 0, -4, 0)
        if text_rect.width() <= 8:
            return

        painter.save()
        painter.setFont(opt.font)
        painter.setClipRect(text_rect)
        fm = painter.fontMetrics()
        selected = bool(opt.state & QStyle.State_Selected)
        normal = opt.palette.color(
            QPalette.HighlightedText if selected else QPalette.Text
        )
        colors = _diff_colors(opt.palette, selected)

        placed, ellipsis_x = _layout_segments(fm, segments, text_rect.width())
        baseline = text_rect.center().y() + (fm.ascent() - fm.descent()) // 2
        top = text_rect.center().y() - fm.height() // 2
        for kind, text, offset in placed:
            width = fm.horizontalAdvance(text)
            left = text_rect.left() + offset
            if kind == airename.DIFF_SAME:
                painter.setPen(normal)
            else:
                fg, bg = colors[kind]
                if bg is not None:
                    painter.fillRect(QRectF(left, top, width, fm.height()), bg)
                painter.setPen(fg)
            painter.drawText(left, baseline, text)
        if ellipsis_x is not None:
            painter.setPen(normal)
            painter.drawText(text_rect.left() + ellipsis_x, baseline, _ELLIPSIS)
        painter.restore()


def _diff_colors(palette: QPalette | None, selected: bool) -> dict[str, tuple[QColor, QColor | None]]:
    """新增 / 删除片段的前景与背景色。（选中行不铺背景，免得和选中色打架）"""
    if selected:
        return {
            airename.DIFF_ADD: (theme.qc("DIFF_SEL_ADD"), None),
            airename.DIFF_DEL: (theme.qc("DIFF_SEL_DEL"), None),
        }
    return {
        airename.DIFF_ADD: (theme.qc("DIFF_ADD_FG"), theme.qc("DIFF_ADD_BG")),
        airename.DIFF_DEL: (theme.qc("DIFF_DEL_FG"), theme.qc("DIFF_DEL_BG")),
    }


def _prefix_fit(text: str, fm, limit: int) -> str:
    """取能塞进 ``limit`` 宽度的最长的开头部分。"""
    if limit <= 0:
        return ""
    used = 0
    for index, char in enumerate(text):
        width = fm.horizontalAdvance(char)
        if used + width > limit:
            return text[:index]
        used += width
    return text


def _suffix_fit(text: str, fm, limit: int) -> str:
    """取能塞进 ``limit`` 宽度的最长的结尾部分。"""
    if limit <= 0:
        return ""
    used = 0
    for index in range(len(text) - 1, -1, -1):
        width = fm.horizontalAdvance(text[index])
        if used + width > limit:
            return text[index + 1 :]
        used += width
    return text


def _layout_segments(
    fm, segments: list[tuple[str, str]], width: int
) -> tuple[list[tuple[str, str, int]], int | None]:
    """把片段排成一行：返回 ``[(种类, 文本, 左边距)]`` 与省略号的左边距。

    放得下就全部照排；放不下就从两头取，中间留省略号。片段本身太长时也只画
    能画得下的开头 / 结尾，保证「有颜色的那块」不会因为省掉而消失。
    """
    items = [
        (kind, text, fm.horizontalAdvance(text)) for kind, text in segments if text
    ]
    if not items:
        return [], None
    if sum(width_ for _k, _t, width_ in items) <= width:
        placed: list[tuple[str, str, int]] = []
        x = 0
        for kind, text, width_ in items:
            placed.append((kind, text, x))
            x += width_
        return placed, None

    ellipsis = fm.horizontalAdvance(_ELLIPSIS)
    left_budget = int(max(0, width - ellipsis) * 0.55)

    left: list[tuple[str, str, int]] = []
    x = 0
    stop_index = len(items)
    left_partial = ""
    for index, (kind, text, width_) in enumerate(items):
        if width_ <= left_budget - x:
            left.append((kind, text, x))
            x += width_
            continue
        piece = _prefix_fit(text, fm, left_budget - x)
        if piece:
            left.append((kind, piece, x))
            x += fm.horizontalAdvance(piece)
        stop_index = index
        left_partial = piece
        break

    right: list[tuple[str, str, int]] = []
    right_x = width
    for index in range(len(items) - 1, -1, -1):
        if index < stop_index:
            break
        kind, text, width_ = items[index]
        if index == stop_index:
            text = text[len(left_partial) :]
            if not text:
                break
            width_ = fm.horizontalAdvance(text)
        room = right_x - (x + ellipsis)
        if width_ > room:
            piece = _suffix_fit(text, fm, room)
            if piece:
                right_x -= fm.horizontalAdvance(piece)
                right.append((kind, piece, right_x))
            break
        right_x -= width_
        right.append((kind, text, right_x))
        if right_x - (x + ellipsis) <= 0:
            break
    right.reverse()
    return left + right, x


class _NeedEdit(QPlainTextEdit):
    """自定义需求输入框：固定为两行文字高度，最多 MAX_NEED_LEN 字。

    保留原 QLineEdit 的调用方式（text / setText / setMaxLength / returnPressed）：
    回车触发 AI 需求分析，Shift+回车换行；超过上限的输入（含粘贴）自动截断。
    """

    returnPressed = Signal()

    # 与 theme.py 里 QPlainTextEdit#needEdit 的上下内边距 / 边框保持一致
    VERTICAL_MARGIN = 5
    BORDER = 1

    def __init__(self, max_length: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("needEdit")
        self._max_length = max(1, int(max_length))
        self._trimming = False
        self.setFont(theme.ui_font(12))
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 文档自带上下边距；固定高度 = 2 行文字 + 上下内边距 + 上下边框，超出两行滚动
        self.document().setDocumentMargin(float(self.VERTICAL_MARGIN))
        line_height = QFontMetrics(self.font()).lineSpacing()
        # +2px 余量：避免两行恰好顶满时 Qt 误判溢出而常驻滚动条
        self.setFixedHeight(
            line_height * 2 + self.VERTICAL_MARGIN * 2 + self.BORDER * 2 + 2
        )
        self.textChanged.connect(self._trim)

    def setMaxLength(self, length: int) -> None:  # noqa: N802 - 沿用 QLineEdit 命名
        self._max_length = max(1, int(length))
        self._trim()

    def maxLength(self) -> int:  # noqa: N802 - 沿用 QLineEdit 命名
        return self._max_length

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:  # noqa: N802 - 沿用 QLineEdit 命名
        self.setPlainText(text)

    def _trim(self) -> None:
        if self._trimming:
            return
        text = self.toPlainText()
        if len(text) <= self._max_length:
            return
        pos = self.textCursor().position()
        self._trimming = True
        self.setPlainText(text[: self._max_length])
        self._trimming = False
        cursor = self.textCursor()
        cursor.setPosition(min(pos, self._max_length))
        self.setTextCursor(cursor)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.returnPressed.emit()
            return
        super().keyPressEvent(event)


class AiRenameView(QWidget):
    settings_requested = Signal()
    # 后台任务里不能直接碰 Qt 控件，事件经信号排队回主线程
    message = Signal(str, str)

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.console = console
        self.cfg = cfg
        self.message.connect(self.console.write)

        self._entries: list[Path] = []
        self._all_files: list[Path] | None = None
        # 记住每种类型上次的勾选状态，重扫时不会把用户的选择冲掉
        self._ext_checked: dict[str, bool] = {}
        self._plan: airename.Plan | None = None
        self._tasks: list[Task] = []
        self._busy = False
        self._loading_types = False

        # --- 第一排：含子目录 / 加文件 / 加目录 ---
        self.recursive_check = QCheckBox("含子目录", self)
        self.recursive_check.setToolTip("添加目录时连子目录一起展开；直接添加的文件不受影响")
        self.recursive_check.setChecked(bool(self.cfg.ainame_recursive))
        self.recursive_check.toggled.connect(self._on_recursive_toggled)

        self.add_files_btn = QPushButton("添加文件…", self)
        self.add_files_btn.setToolTip("把一个或多个文件加入待改名列表")
        self.add_files_btn.clicked.connect(self.add_files)

        self.add_dir_btn = QPushButton("添加目录…", self)
        self.add_dir_btn.setToolTip("把整个目录里的文件加入待改名列表（是否含子目录看左边的勾选框）")
        self.add_dir_btn.clicked.connect(self.add_dir)

        self.clear_btn = QPushButton("清空列表", self)
        self.clear_btn.clicked.connect(self.clear_entries)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.recursive_check)
        top.addSpacing(4)
        top.addWidget(self.add_files_btn)
        top.addWidget(self.add_dir_btn)
        top.addSpacing(6)
        top.addWidget(self.clear_btn)
        top.addStretch(1)

        # --- 已选文件 / 目录 ---
        self.picked = QListWidget(self)
        self.picked.setObjectName("picked")
        self.picked.setFrameShape(QFrame.StyledPanel)
        self.picked.setSelectionMode(QAbstractItemView.NoSelection)
        self.picked.setFocusPolicy(Qt.NoFocus)
        self.picked.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.picked.setFixedHeight(34)

        # --- 扫描出的文件类型：勾选的才参与改名 ---
        self.types_all_btn = QToolButton(self)
        self.types_all_btn.setText("全选")
        self.types_all_btn.setAutoRaise(True)
        self.types_all_btn.setCursor(Qt.PointingHandCursor)
        self.types_all_btn.setToolTip("勾选全部文件类型")
        self.types_all_btn.clicked.connect(lambda: self._set_all_types(True))

        self.types_none_btn = QToolButton(self)
        self.types_none_btn.setText("全不选")
        self.types_none_btn.setAutoRaise(True)
        self.types_none_btn.setCursor(Qt.PointingHandCursor)
        self.types_none_btn.setToolTip("取消勾选全部文件类型（不删列表，只是不处理）")
        self.types_none_btn.clicked.connect(lambda: self._set_all_types(False))

        self.types = QListWidget(self)
        self.types.setObjectName("types")
        self.types.setFrameShape(QFrame.StyledPanel)
        self.types.setSelectionMode(QAbstractItemView.NoSelection)
        self.types.setFocusPolicy(Qt.NoFocus)
        self.types.setViewMode(QListView.IconMode)
        self.types.setFlow(QListView.LeftToRight)
        self.types.setWrapping(True)
        self.types.setResizeMode(QListView.Adjust)
        self.types.setMovement(QListView.Static)
        self.types.setWordWrap(False)
        self.types.setSpacing(2)
        self.types.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.types.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.types.setFixedHeight(60)
        self.types.setToolTip("添加文件或目录后自动扫描；只有勾选的类型才会改名、才会提交给 AI")
        self.types.itemChanged.connect(self._on_type_changed)

        types_opts = QVBoxLayout()
        types_opts.setContentsMargins(0, 0, 0, 0)
        types_opts.setSpacing(2)
        types_opts.addStretch(1)
        types_opts.addWidget(self.types_all_btn, 0, Qt.AlignmentFlag.AlignRight)
        types_opts.addWidget(self.types_none_btn, 0, Qt.AlignmentFlag.AlignRight)
        types_opts.addStretch(1)

        types_row = QHBoxLayout()
        types_row.setSpacing(6)
        types_row.addWidget(self.types, 1)
        types_row.addLayout(types_opts)

        # --- 自定义需求（两行文字高度，最多 120 字）---
        self.need_edit = _NeedEdit(airename.MAX_NEED_LEN, self)
        self.need_edit.setPlaceholderText(
            f"简要说明改名需求，最多 {airename.MAX_NEED_LEN} 字（回车开始分析，Shift+回车换行）"
        )
        self.need_edit.setMaxLength(airename.MAX_NEED_LEN)
        self.need_edit.setToolTip(
            "例子：\n"
            "· 把「异世界舅舅」加到集号前面\n"
            "· 去掉方括号里的字幕组名\n"
            "· 简体字幕标记改成 .chs\n"
            f"最多 {airename.MAX_NEED_LEN} 字；回车开始分析，Shift+回车换行"
        )
        # QPlainTextEdit.textChanged 不带文本参数，统一从控件读取当前值
        self.need_edit.textChanged.connect(
            lambda: self._update_counter(self.need_edit.text())
        )
        self.need_edit.returnPressed.connect(self.analyze_now)

        self.counter = QLabel(f"0/{airename.MAX_NEED_LEN}", self)
        self.counter.setStyleSheet(f"color: {theme.MUTED_INK};")
        self.counter.setToolTip(f"需求最多 {airename.MAX_NEED_LEN} 字")
        self.counter.setMinimumWidth(44)

        self.analyze_btn = QPushButton("AI 需求分析", self)
        self.analyze_btn.setToolTip("把这批文件名和需求交给在线模型，先出改名建议，不动硬盘")
        self.analyze_btn.setDefault(True)
        self.analyze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.analyze_btn.clicked.connect(self.analyze_now)
        set_variant(self.analyze_btn, "primary")

        self.apply_btn = QPushButton("执行重命名", self)
        self.apply_btn.setToolTip("按表格里的新名字真正改名，可撤销（minxi rename undo）")
        self.apply_btn.setEnabled(False)
        self.apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_btn.clicked.connect(self.apply_now)

        need_row = QHBoxLayout()
        need_row.setSpacing(8)
        need_row.addWidget(QLabel("自定义需求", self))
        need_row.addWidget(self.need_edit, 1)
        need_row.addWidget(self.counter)
        need_row.addSpacing(4)
        need_row.addWidget(self.analyze_btn)
        need_row.addWidget(self.apply_btn)

        # --- 历史需求 ---
        self.history = QListWidget(self)
        self.history.setObjectName("history")
        self.history.setFrameShape(QFrame.StyledPanel)
        self.history.setSelectionMode(QAbstractItemView.NoSelection)
        self.history.setFocusPolicy(Qt.NoFocus)
        self.history.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.history.setFixedHeight(34)
        self.history.setToolTip(
            f"历史需求：点一下填回输入框，最多保留 {HISTORY_LIMIT} 条"
        )

        # --- 预览表 ---
        self.table = QTableWidget(0, 3, self)
        self.table.setObjectName("plan")
        self.table.setHorizontalHeaderLabels(["旧名称", "新名称", "执行状态"])
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        # 列宽全部跟着窗口伸缩，永远不会横向溢出
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.table.setColumnWidth(2, 96)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # 旧 / 新名称列：差异片段单独上色（背景 + 字色）
        self._name_delegate = _NameDiffDelegate(self.table)
        self.table.setItemDelegateForColumn(0, self._name_delegate)
        self.table.setItemDelegateForColumn(1, self._name_delegate)
        self.table.horizontalHeaderItem(0).setToolTip(
            "旧名称：红底 = 被删掉或替换掉的部分"
        )
        self.table.horizontalHeaderItem(1).setToolTip(
            "新名称：绿底 = 新增或替换后的部分"
        )

        self.summary = QLabel("还没有添加文件", self)
        self.summary.setProperty("role", "hint")
        self.summary.setWordWrap(True)

        # 差异配色说明：有真正的新名字时才现身
        self.legend = QLabel("旧名称红底 = 删除 / 替换掉的部分　新名称绿底 = 新增 / 替换后的部分", self)
        self.legend.setProperty("role", "hint")
        self.legend.setVisible(False)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.summary, 1)
        bottom.addWidget(self.legend, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "文件批量重命名AI",
                "勾好文件和目录，写一句需求（历史需求点一下填回）；自动扫描类型，"
                "仅勾选类型参与改名、不动内容，先预览再执行。",
            )
        )
        layout.addLayout(top)
        layout.addWidget(self.picked)
        layout.addLayout(types_row)
        layout.addLayout(need_row)
        layout.addWidget(self.history)
        layout.addWidget(self.table, 1)
        layout.addLayout(bottom)

        self._fill_history()

    # ------------------------------------------------------------------ 列表

    def _recursive(self) -> bool:
        return self.recursive_check.isChecked()

    def _on_recursive_toggled(self, enabled: bool) -> None:
        self.cfg.ainame_recursive = bool(enabled)
        self._save_cfg()
        self._invalidate()
        if self._entries:
            self._start_scan()
        else:
            self._refresh_preview()

    def _invalidate(self) -> None:
        self._plan = None
        self.apply_btn.setEnabled(False)

    def _fit_list(self, widget: QListWidget, count: int) -> None:
        """列表按内容收缩：一两条时不至于空占半屏，多了滚动。"""
        height = 8 + 26 * min(count, 4)
        widget.setFixedHeight(max(34, min(118, height)))

    def _refresh_picked(self) -> None:
        self.picked.clear()
        for index, path in enumerate(self._entries):
            is_dir = path.is_dir()
            label = f"目录：{path.name or str(path)}" if is_dir else f"文件：{path.name}"
            tooltip = str(path) + ("\n扫描时展开成该目录下的文件" if is_dir else "")
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 26))
            self.picked.addItem(item)
            row = _Row(label, tooltip, self.picked)
            row.remove_btn.clicked.connect(lambda _checked=False, i=index: self._remove_entry(i))
            self.picked.setItemWidget(item, row)
        self._fit_list(self.picked, len(self._entries))
        if self._plan is None:
            # 已经有分析结果时不能重建表，否则状态列会被「待分析」冲掉
            self._refresh_preview()

    def _remove_entry(self, index: int) -> None:
        if self._busy or not (0 <= index < len(self._entries)):
            return
        removed = self._entries.pop(index)
        self._invalidate()
        self._refresh_picked()
        self._start_scan()
        self.console.write(f"已从列表移除：{removed}", "info")

    def clear_entries(self) -> None:
        if self._busy or not self._entries:
            return
        self._entries.clear()
        self._all_files = []
        self._ext_checked.clear()
        self._invalidate()
        self._refresh_picked()
        self._refresh_types()
        self.console.write("待改名列表已清空（硬盘上的文件没有动）。", "info")

    def add_files(self) -> None:
        if self._busy:
            return
        start = self.cfg.ainame_last_dir or str(Path.home())
        chosen, _filter = QFileDialog.getOpenFileNames(
            self, "选择要改名的文件", start, "所有文件 (*)"
        )
        if not chosen:
            return
        self._add([Path(item) for item in chosen])

    def add_dir(self) -> None:
        if self._busy:
            return
        start = self.cfg.ainame_last_dir or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择目录", start)
        if not chosen:
            return
        self._add([Path(chosen)])

    def _add(self, paths: list[Path]) -> None:
        known = {os.path.normcase(str(p)) for p in self._entries}
        added = 0
        for path in paths:
            key = os.path.normcase(str(path))
            if key in known:
                continue
            known.add(key)
            self._entries.append(path)
            added += 1
        if not added:
            self.console.write("这些条目已经在列表里了。", "warn")
            return
        last = paths[-1]
        self.cfg.ainame_last_dir = str(last if last.is_dir() else last.parent)
        self._save_cfg()
        self._invalidate()
        self._refresh_picked()
        self._start_scan()
        self.console.write(f"已加入 {added} 项到待改名列表，正在扫描文件类型…", "info")

    def _save_cfg(self) -> None:
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    # ------------------------------------------------------------------ 扫描

    def _start_scan(self) -> None:
        """重新展开目录并刷新文件类型；添加 / 移除条目、切换「含子目录」时跑。"""
        self._all_files = None
        if not self._entries:
            self._on_scanned([])
            return
        self._set_busy(True)
        self.summary.setText("正在扫描文件…")
        entries = list(self._entries)
        recursive = self._recursive()

        def work() -> list[Path]:
            return airename.expand(entries, recursive=recursive)

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, files: list[Path]) -> None:
        self._set_busy(False)
        self._all_files = list(files)
        self._refresh_types()
        if self._plan is None:
            self._refresh_preview()
        else:
            self.apply_btn.setEnabled(self._can_apply())
        if files or self._entries:
            self.console.write(
                f"扫描完成：{len(files)} 个文件、{self.types.count()} 种类型"
                f"（已勾选 {len(self._checked_exts())} 种）",
                "info",
            )

    def _refresh_types(self) -> None:
        """按扫描结果重建类型勾选框；已有类型保留用户上次的选择。"""
        found = airename.scan_types(self._all_files or [])
        for ext, _count in found:
            self._ext_checked.setdefault(ext, airename.default_checked(ext))

        self._loading_types = True
        try:
            self.types.clear()
            for ext, count in found:
                text = f"{airename.ext_label(ext)}  {count}"
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, ext)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.Checked if self._ext_checked[ext] else Qt.Unchecked
                )
                item.setToolTip(self._type_tooltip(ext, count))
                width = self.types.fontMetrics().horizontalAdvance(text) + 52
                item.setSizeHint(QSize(width, TYPE_ITEM_HEIGHT))
                self.types.addItem(item)
        finally:
            self._loading_types = False

        has_types = bool(found)
        self.types_all_btn.setEnabled(has_types)
        self.types_none_btn.setEnabled(has_types)
        self._update_types_caption()

    def _type_tooltip(self, ext: str, count: int) -> str:
        reason = (
            "常见配置文件，默认不勾选"
            if ext in airename.CONFIG_EXTS
            else "默认勾选"
        )
        return (
            f"{airename.ext_label(ext)}：{count} 个文件\n{reason}；"
            "取消勾选后这些文件不会改名，也不会提交给 AI"
        )

    def _update_types_caption(self) -> None:
        """把「已勾选几种类型」同步到文件类型面板的悬停提示里（不再单独占一行）。"""
        total = self.types.count()
        if not total:
            self.types.setToolTip("添加文件或目录后自动扫描；只有勾选的类型才会改名、才会提交给 AI")
            return
        picked = len(self._checked_exts())
        self.types.setToolTip(
            f"已勾选 {picked}/{total} 种文件类型；只有勾选的类型才会改名、才会提交给 AI"
        )

    def _checked_exts(self) -> set[str]:
        picked: set[str] = set()
        for row in range(self.types.count()):
            item = self.types.item(row)
            if item.checkState() == Qt.Checked:
                picked.add(item.data(Qt.UserRole) or "")
        return picked

    def _count_of_ext(self, ext: str) -> int:
        return sum(1 for path in (self._all_files or []) if airename.ext_key(path) == ext)

    def _on_type_changed(self, item: QListWidgetItem) -> None:
        if self._loading_types:
            return
        ext = item.data(Qt.UserRole) or ""
        checked = item.checkState() == Qt.Checked
        self._ext_checked[ext] = checked
        item.setToolTip(self._type_tooltip(ext, self._count_of_ext(ext)))
        self._update_types_caption()
        self._invalidate()
        self._refresh_preview()
        label = airename.ext_label(ext)
        self.console.write(
            f"{'已勾选' if checked else '已取消勾选'}文件类型 {label}", "info"
        )

    def _set_all_types(self, checked: bool) -> None:
        if self._busy or not self.types.count():
            return
        self._loading_types = True
        try:
            for row in range(self.types.count()):
                item = self.types.item(row)
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
                self._ext_checked[item.data(Qt.UserRole) or ""] = checked
        finally:
            self._loading_types = False
        self._update_types_caption()
        self._invalidate()
        self._refresh_preview()

    def _all_known_files(self) -> list[Path]:
        if self._all_files is None:
            self._all_files = airename.expand(
                self._entries, recursive=self._recursive()
            )
            self._refresh_types()
        return self._all_files

    def _selected_files(self) -> list[Path]:
        """真正参与改名的文件：既有条目里、类型又被勾选的那些。"""
        files = self._all_known_files()
        picked = self._checked_exts()
        if picked:
            return [path for path in files if airename.ext_key(path) in picked]
        if not self.types.count():
            # 还没扫出类型（例如刚清空又加了文件），退回「配置文件以外全要」
            return [
                path for path in files if airename.default_checked(airename.ext_key(path))
            ]
        return []

    # ------------------------------------------------------------------ 需求

    def _update_counter(self, text: str) -> None:
        count = len(text)
        self.counter.setText(f"{count}/{airename.MAX_NEED_LEN}")
        color = theme.MUTED_INK if count <= airename.MAX_NEED_LEN - 4 else theme.AMBER
        self.counter.setStyleSheet(f"color: {color};")

    def _fill_history(self) -> None:
        self.history.clear()
        for index, need in enumerate(self.cfg.ainame_history[:HISTORY_LIMIT]):
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 26))
            self.history.addItem(item)
            row = _Row(need, "点击填入自定义需求", self.history)
            row.setCursor(Qt.PointingHandCursor)
            row.clicked.connect(lambda i=index: self._use_history(i))
            row.remove_btn.setToolTip("删除这条历史需求")
            row.remove_btn.clicked.connect(
                lambda _checked=False, i=index: self._remove_history(i)
            )
            self.history.setItemWidget(item, row)
        self._fit_list(self.history, len(self.cfg.ainame_history[:HISTORY_LIMIT]))

    def _use_history(self, index: int) -> None:
        history = self.cfg.ainame_history
        if 0 <= index < len(history):
            self.need_edit.setText(history[index])
            self.need_edit.setFocus()
            self.need_edit.selectAll()

    def _remove_history(self, index: int) -> None:
        history = self.cfg.ainame_history
        if not (0 <= index < len(history)):
            return
        removed = history.pop(index)
        self._save_cfg()
        self._fill_history()
        self.console.write(f"已删除历史需求：{removed}", "info")

    def _remember_need(self, need: str) -> None:
        need = need.strip()
        if not need:
            return
        history = [item for item in self.cfg.ainame_history if item != need]
        history.insert(0, need)
        self.cfg.ainame_history = history[:HISTORY_LIMIT]
        self._save_cfg()
        self._fill_history()

    # ------------------------------------------------------------------ 任务

    def _start_task(self, fn, on_done) -> None:
        task = Task(fn)
        task.finished.connect(on_done)
        task.failed.connect(self._on_failed)
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _msg, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.console.write(f"操作失败：{message}", "error")
        self.summary.setText("操作失败，详情见下方终端")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.add_files_btn, self.add_dir_btn, self.clear_btn,
            self.recursive_check, self.types, self.types_all_btn,
            self.types_none_btn, self.analyze_btn, self.history,
        ):
            widget.setEnabled(not busy)
        self.apply_btn.setEnabled(not busy and self._can_apply())

    def _can_apply(self) -> bool:
        return bool(self._plan and self._plan.ready)

    # ------------------------------------------------------------------ 分析

    def _llm_config(self) -> llm.LlmConfig:
        return llm.LlmConfig(
            base_url=self.cfg.llm_base_url,
            model=self.cfg.llm_model,
            api_key=llm.resolve_key(self.cfg.llm_api_key),
            max_items=self.cfg.llm_max_items,
        )

    def analyze_now(self) -> None:
        if self._busy:
            return
        if not self._entries:
            self.console.write("先添加文件或目录。", "warn")
            self.summary.setText("还没有添加文件")
            return
        need = " ".join(self.need_edit.text().split())
        if not need:
            self.console.write("先在输入框里写一句改名需求。", "warn")
            self.need_edit.setFocus()
            return

        files = self._selected_files()
        if not files:
            self.console.write("没有勾选任何文件类型，先把要改名的类型勾上。", "warn")
            self.summary.setText("未勾选文件类型 · 上方勾选后才会提交给 AI")
            return

        cfg = self._llm_config()
        # 纯替换需求（「把 A 换成 B」）在本地算得出结果，没配模型也能用
        local_rules = airename.parse_replace_rules(need)
        if not cfg.ready and not local_rules:
            answer = QMessageBox.question(
                self,
                "需要先配置在线 AI 服务",
                "「AI 需求分析」要把文件名和需求发给在线大模型，"
                "现在还没有配置接口地址、模型或 API Key。\n\n要现在去「设置」里填写吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer == QMessageBox.Yes:
                self.settings_requested.emit()
            return

        self.console.echo(self._argv("plan", need))
        self._remember_need(need)
        self._set_busy(True)
        if local_rules:
            self.summary.setText(
                f"正在按字面替换计算 {len(files)} 个文件的名称…"
            )
        else:
            self.summary.setText(
                f"正在请 {cfg.model} 分析 {len(files)} 个文件的名称…"
            )

        def work() -> airename.Plan:
            return airename.analyze(
                files, need, cfg, on_event=self.message.emit
            )

        self._start_task(work, self._on_analyzed)

    def _on_analyzed(self, plan: airename.Plan) -> None:
        self._set_busy(False)
        self._plan = plan
        self._fill_table()
        self.apply_btn.setEnabled(self._can_apply())

        if plan.error and not plan.proposals:
            self.console.write(plan.error, "error")
            self.summary.setText(plan.error)
            return
        if plan.error:
            self.console.write(f"AI 分析未完成：{plan.error}", "error")
            self.summary.setText(f"{plan.summary()} · {plan.error}")
            return

        if plan.local:
            self.console.write(
                f"字面替换完成（本地计算，未调用模型）：{plan.summary()}",
                "ok" if plan.ready else "warn",
            )
        else:
            self.console.write(
                f"AI 分析完成（{'命中缓存' if plan.cached else '在线调用'}）：{plan.summary()}",
                "ok" if plan.ready else "warn",
            )
        for proposal in plan.proposals:
            if proposal.status in (airename.STATUS_CONFLICT, airename.STATUS_INVALID):
                self.console.write(
                    f"  {proposal.source.name}：{proposal.status} —— {proposal.detail}", "warn"
                )
        self.summary.setText(plan.summary() + (" · 确认无误后点「执行重命名」" if plan.ready else ""))

    # ------------------------------------------------------------------ 执行

    def apply_now(self) -> None:
        if self._busy:
            return
        plan = self._plan
        if plan is None:
            self.console.write("先点「AI 需求分析」出方案，再执行。", "warn")
            return
        ready = plan.ready
        if not ready:
            self.console.write("没有可执行的条目。", "warn")
            return
        if " ".join(self.need_edit.text().split()) != plan.need:
            self.console.write("需求改过了，先重新点「AI 需求分析」，再执行。", "warn")
            self.summary.setText("需求已修改，请重新分析")
            return

        skipped = len(plan.proposals) - len(ready)
        detail = f"将重命名 {len(ready)} 个文件。"
        if skipped:
            detail += f"\n另有 {skipped} 条状态不是「待执行」（未变 / 未返回 / 冲突 / 无效 / 失败），不会动。"
        detail += (
            "\n\n执行采用两阶段提交，中途失败会整体回滚；"
            "事后可用「rename undo」撤销。\n"
            f"需求：{plan.need}"
        )
        answer = QMessageBox.question(
            self,
            "确认重命名",
            detail,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        self.console.echo(self._argv("run", plan.need, yes=True))
        self._set_busy(True)
        self.summary.setText(f"正在重命名 {len(ready)} 个文件…")

        def on_event(message: str, level: str) -> None:
            # 逐条的两阶段日志太啰嗦，只把出错的带回界面
            if level in {"error", "warn"}:
                self.message.emit(message, level)

        def work() -> airename.Plan:
            return airename.apply(plan, on_event)

        self._start_task(work, self._on_applied)

    def _on_applied(self, plan: airename.Plan) -> None:
        self._set_busy(False)
        self._plan = plan
        self._fill_table()

        if plan.state == "已完成":
            mapping = {
                os.path.normcase(str(p.source)): p.target
                for p in plan.proposals
                if p.status == airename.STATUS_DONE
            }
            self._entries = [
                mapping.get(os.path.normcase(str(entry)), entry) for entry in self._entries
            ]
            if self._all_files is not None:
                self._all_files = [
                    mapping.get(os.path.normcase(str(path)), path)
                    for path in self._all_files
                ]
            self._refresh_picked()
            self.console.write(
                f"完成 {plan.count(airename.STATUS_DONE)} 个文件的重命名"
                f"（日志 {plan.journal_id}）；撤销：minxi rename undo",
                "ok",
            )
        else:
            self.console.write(f"重命名未完成：{plan.error or plan.state}", "error")

        self.summary.setText(plan.summary())
        self.apply_btn.setEnabled(self._can_apply())

    def _argv(self, verb: str, need: str, *, yes: bool = False) -> list[str]:
        argv = ["ainame", verb]
        argv += [str(path) for path in self._entries]
        argv += ["--need", need]
        if not self._recursive():
            argv.append("--no-recursive")
        picked = self._checked_exts()
        everything = {ext for ext, _count in airename.scan_types(self._all_files or [])}
        if everything and picked != everything:
            argv += [
                "--ext",
                ",".join(airename.ext_cli_value(ext) for ext in sorted(picked)),
            ]
        if yes:
            argv.append("--yes")
        return argv

    # ------------------------------------------------------------------ 呈现

    def _refresh_preview(self) -> None:
        """还没分析时，先把待改名的文件摊出来（只摊前几百行，防止大目录卡住）。"""
        files = self._selected_files()
        total = len(self._all_files or [])
        self.legend.setVisible(False)
        self.table.setRowCount(0)
        for path in files[:PREVIEW_ROWS]:
            self._add_row(path.name, "—", "待分析", theme.qc("idle"), str(path), "", "还没做 AI 分析")
        if not self._entries:
            self.summary.setText("还没有添加文件")
            return
        if not total:
            self.summary.setText("列表里没有可改名的文件")
            return
        if not files:
            self.summary.setText(
                f"扫描到 {total} 个文件，但没有勾选任何类型 · 勾选上方的文件类型才会改名"
            )
            return
        note = f"已选 {len(self._entries)} 项，扫描到 {total} 个文件，参与改名 {len(files)} 个"
        if len(files) > PREVIEW_ROWS:
            note += f"（表里只预览前 {PREVIEW_ROWS} 行）"
        self.summary.setText(note + " · 点「AI 需求分析」出方案")

    def _fill_table(self) -> None:
        plan = self._plan
        if plan is None:
            self._refresh_preview()
            return

        self.table.setRowCount(0)
        self.legend.setVisible(any(p.changed for p in plan.proposals))
        for proposal in plan.proposals:
            status = proposal.status
            if status == airename.STATUS_DONE:
                color = theme.qc("ok")
            elif status == airename.STATUS_READY:
                color = theme.qc("ai")
            elif status in (airename.STATUS_CONFLICT, airename.STATUS_INVALID,
                            airename.STATUS_FAILED):
                color = theme.qc("bad")
            elif status == airename.STATUS_MISSING:
                color = theme.qc("pending")
            else:
                color = theme.qc("idle")
            new_name = proposal.new_name if proposal.changed else "—"
            tip = proposal.reason or proposal.detail or "与原名相同"
            if proposal.detail and proposal.reason:
                tip = f"{proposal.reason}\n{proposal.detail}"
            self._add_row(
                proposal.source.name,
                new_name,
                status,
                color,
                str(proposal.source),
                str(proposal.target) if proposal.changed else "",
                tip,
            )

    def _add_row(
        self,
        old_name: str,
        new_name: str,
        status: str,
        color: QColor,
        old_tip: str,
        new_tip: str,
        tip: str,
    ) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)

        old_item = QTableWidgetItem(old_name)
        old_item.setToolTip(old_tip)

        new_item = QTableWidgetItem(new_name)
        if new_tip:
            new_item.setToolTip(new_tip)
        else:
            new_item.setForeground(theme.qc("muted_ink"))

        status_item = QTableWidgetItem(status)
        status_item.setForeground(color)
        status_item.setToolTip(tip)

        # 有真正的新名字时，把差异挂在两列上：旧名标「删掉的」，新名标「加上的」
        if new_name and new_name not in {"—", old_name}:
            segments = airename.diff_names(old_name, new_name)
            old_item.setData(
                DIFF_ROLE,
                [(kind, text) for kind, text in segments if kind != airename.DIFF_ADD],
            )
            new_item.setData(
                DIFF_ROLE,
                [(kind, text) for kind, text in segments if kind != airename.DIFF_DEL],
            )

        for column, item in enumerate((old_item, new_item, status_item)):
            self.table.setItem(row, column, item)

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：重铺计数与预览表的颜色。"""
        self._update_counter(self.need_edit.text())
        if self._plan is None:
            self._refresh_preview()
        else:
            self._fill_table()

    def is_busy(self) -> bool:
        return self._busy
