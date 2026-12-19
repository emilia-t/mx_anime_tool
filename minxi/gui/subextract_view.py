"""MKV 内嵌字幕提取工作台：选目录 → 并发提取 → 实时进度 / 结果树 + 终端日志。

页面只做呈现和调度，提取规则都在 ``core.subextract``：
递归扫描目录下所有 ``.mkv``（扩展名不区分大小写），用线程池并发把每条内嵌字幕流
导出到源视频同级目录，文件名 ``基础名.extractmx.语言代码.扩展名``，绝不覆盖已有文件。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import subextract
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import page_header, set_variant

COLUMNS = ("MKV 文件", "字幕流", "语言代码", "格式", "状态", "输出字幕 / 说明")
WIDTHS = (None, 156, 74, 78, 88, None)  # None = 拉伸
ROW_HEIGHT = 28
HEADER_TIPS = (
    "源 .mkv 文件（相对扫描目录；悬停看完整路径）",
    "字幕轨号与编码（如「轨 #3 · ASS」）",
    "规范化后的输出语言代码（jp / zh / en / cc…；悬停看原始语言元数据）",
    "输出字幕的标准扩展名（ASS / SSA / SRT / WebVTT / SUP）",
    "等待中 / 提取中 / 成功 / 跳过 / 失败 / 已取消",
    "输出字幕文件名，或跳过 / 失败原因；悬停看完整路径，双击成功行打开所在目录",
)


class SubextractView(QWidget):
    """「MKV内嵌字幕提取」页。"""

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
        self._report: subextract.ExtractReport | None = None
        self._tasks: list[Task] = []
        self._busy = False
        self._paused = False
        self._control: subextract.ExtractControl | None = None
        self._total_files = 0
        self._done_files = 0
        self._scan_root: Path | None = None
        self._last_files: list[Path] = []
        self._nodes: dict[str, QTreeWidgetItem] = {}
        self._results: dict[str, subextract.FileResult] = {}

        # --- 目录 ---
        self.dir_edit = QLineEdit(self)
        self.dir_edit.setPlaceholderText("扫描目录（递归查找所有 .mkv）")
        self.dir_edit.setText(cfg.subextract_dir)
        self.dir_edit.setCursorPosition(0)
        self.dir_edit.setClearButtonEnabled(True)
        self.dir_edit.returnPressed.connect(self.extract_all)

        self.browse_btn = QPushButton("浏览…", self)
        self.browse_btn.setToolTip("选择要扫描的目录")
        self.browse_btn.clicked.connect(self._browse)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("扫描目录", self), 0, 0)
        grid.addWidget(self.dir_edit, 0, 1)
        grid.addWidget(self.browse_btn, 0, 2)
        grid.setColumnStretch(1, 1)

        # --- 提取字幕类型 ---
        self.type_panel = QFrame(self)
        self.type_panel.setObjectName("optionPanel")
        panel = QVBoxLayout(self.type_panel)
        panel.setContentsMargins(12, 9, 12, 10)
        panel.setSpacing(5)
        type_title = QLabel("提取字幕类型", self)
        type_title.setProperty("role", "section")
        panel.addWidget(type_title)

        text_row = QHBoxLayout()
        text_row.setSpacing(10)
        self.text_cb = QCheckBox("文本字幕格式", self)
        self.text_cb.setChecked(True)
        self.text_cb.setToolTip(
            "默认勾选：提取 MKV 里的文本字幕流（ASS / SSA / SRT / WebVTT）"
        )
        self.text_formats = QLabel(
            ".ass · .ssa · .srt · .vtt · .smi · .sami · .lrc · .sub · .sbv · .cap · .asc",
            self,
        )
        self.text_formats.setProperty("role", "hint")
        self.text_formats.setToolTip("文本字幕格式（Textual Subtitles）")
        text_row.addWidget(self.text_cb)
        text_row.addWidget(self.text_formats)
        text_row.addStretch(1)
        panel.addLayout(text_row)

        graphic_row = QHBoxLayout()
        graphic_row.setSpacing(10)
        self.graphic_cb = QCheckBox("图形字幕格式", self)
        self.graphic_cb.setChecked(False)
        self.graphic_cb.setToolTip(
            "默认不勾选：提取图形字幕流（PGS → .sup；VobSub .idx + .sub 等暂不支持导出）；"
            "勾选后位图解码 / 封装会更耗时"
        )
        self.graphic_formats = QLabel(".sup · .idx + .sub", self)
        self.graphic_formats.setProperty("role", "hint")
        self.graphic_formats.setToolTip("图形字幕格式（Graphical Subtitles）")
        graphic_row.addWidget(self.graphic_cb)
        graphic_row.addWidget(self.graphic_formats)
        graphic_row.addStretch(1)
        panel.addLayout(graphic_row)

        self.graphic_warn = QLabel(
            "提示：图形字幕需解码位图，勾选后提取耗时会明显更久。", self
        )
        self.graphic_warn.setProperty("role", "notice")
        self.graphic_warn.setToolTip(
            "图形字幕是逐帧位图，需要解码 / 封装，比文本字幕慢得多；不勾选时直接跳过。"
        )
        panel.addWidget(self.graphic_warn)

        # --- 动作 ---
        self.extract_btn = QPushButton("开始提取", self)
        self.extract_btn.setDefault(True)
        self.extract_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.extract_btn.setToolTip("并发提取所有内嵌字幕（不覆盖已有文件）")
        self.extract_btn.clicked.connect(self.extract_all)
        set_variant(self.extract_btn, "primary")

        self.pause_btn = QPushButton("暂停", self)
        self.pause_btn.setToolTip("暂停提取；再次点击继续")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._toggle_pause)

        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setToolTip("取消提取，已生成的输出保留")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel)
        set_variant(self.cancel_btn, "danger")

        self.open_btn = QPushButton("打开目录", self)
        self.open_btn.setToolTip("在文件管理器里打开扫描目录")
        self.open_btn.clicked.connect(self.open_root)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.extract_btn)
        bar.addWidget(self.pause_btn)
        bar.addWidget(self.cancel_btn)
        bar.addStretch(1)
        bar.addWidget(self.open_btn)

        hint_text = (
            "递归扫描 .mkv，字幕导出到视频同级目录：基础名.extractmx.语言码.扩展名；"
            "重名加 .s01/.s02，已有文件不覆盖。"
        )
        self.hint = QLabel(hint_text, self)
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)

        # --- 进度（仅提取时显示）---
        self.progress_label = QLabel("", self)
        self.progress_label.setProperty("role", "hint")
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedHeight(18)
        self.progress_bar.setMinimumWidth(220)
        self.progress_bar.setMaximumWidth(260)
        self.progress_bar.setRange(0, 0)
        self.progress_row = QWidget(self)
        row = QHBoxLayout(self.progress_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(self.progress_label, 1)
        row.addWidget(self.progress_bar)
        self.progress_row.setVisible(False)

        # --- 结果树：MKV 文件为父节点，字幕流挂在下面 ---
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("plan")
        self.tree.setColumnCount(len(COLUMNS))
        self.tree.setHeaderLabels(list(COLUMNS))
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        self.tree.setAlternatingRowColors(True)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(14)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setWordWrap(False)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setUniformRowHeights(True)
        self.tree.itemDoubleClicked.connect(self._open_item)

        header = self.tree.header()
        for index, width in enumerate(WIDTHS):
            if width is None:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                self.tree.setColumnWidth(index, width)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for index, tip in enumerate(HEADER_TIPS):
            self.tree.headerItem().setToolTip(index, tip)

        self.summary = QLabel("尚未提取", self)
        self.summary.setProperty("role", "hint")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "MKV内嵌字幕提取",
                "递归扫描 .mkv，并发提取内嵌字幕到视频同级目录（不覆盖已有文件）。",
            )
        )
        layout.addLayout(grid)
        layout.addWidget(self.type_panel)
        layout.addLayout(bar)
        layout.addWidget(self.progress_row)
        layout.addWidget(self.hint)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.summary)

    # ------------------------------------------------------------------ 目录 / 任务

    def _argv(self) -> list[str]:
        return ["subextract", self.dir_edit.text().strip()]

    def _browse(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        current = self.dir_edit.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择要提取字幕的目录", start)
        if chosen:
            self.dir_edit.setText(chosen)

    def _remember(self) -> None:
        self.cfg.subextract_dir = self.dir_edit.text().strip()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def _start_task(self, build, on_done, on_progress=None) -> None:
        """``build(task)`` 返回后台执行函数，便于在任务函数里使用 ``task.progress``。"""
        task = Task()
        task.set_fn(build(task))
        task.finished.connect(on_done)
        task.failed.connect(self._on_failed)
        if on_progress is not None:
            task.progress.connect(on_progress)
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _message, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.extract_btn,
            self.dir_edit,
            self.browse_btn,
            self.text_cb,
            self.graphic_cb,
        ):
            widget.setEnabled(not busy)
        self.pause_btn.setEnabled(busy)
        self.cancel_btn.setEnabled(busy)
        self.pause_btn.setText("暂停")
        if not busy:
            self._paused = False
            self._control = None
        # 提取在后台跑，「打开目录」不依赖提取结果，始终可用
        self.open_btn.setEnabled(True)

    def is_busy(self) -> bool:
        return self._busy

    def is_paused(self) -> bool:
        return self._paused

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.progress_row.setVisible(False)
        self.console.write(f"字幕提取失败：{message}", "error")
        self.summary.setText("提取失败，详情见下方终端")

    # ------------------------------------------------------------------ 提取

    def extract_all(self) -> None:
        if self._busy:
            return
        folder = self.dir_edit.text().strip()
        if not folder:
            self.console.write("请先选择要扫描的目录。", "error")
            self.summary.setText("还没选目录")
            return
        include_text = self.text_cb.isChecked()
        include_graphic = self.graphic_cb.isChecked()
        if not include_text and not include_graphic:
            self.console.write(
                "请至少选择一种字幕类型（文本字幕格式 / 图形字幕格式）。", "error"
            )
            self.summary.setText("请至少选择一种字幕类型")
            return
        self.console.echo(self._argv())
        self._report = None
        self._reset_run()
        self.tree.clear()
        self._nodes.clear()
        self._results.clear()
        self.summary.setText("准备提取…")
        self.progress_label.setText("正在扫描目录…")
        self.progress_bar.setRange(0, 0)
        self.progress_row.setVisible(True)
        control = subextract.ExtractControl()
        self._control = control
        self._set_busy(True)

        def build(task: Task):
            return lambda: subextract.extract_dir(
                folder,
                control=control,
                include_text=include_text,
                include_graphic=include_graphic,
                on_event=lambda event: task.progress.emit(event),
            )

        self._start_task(build, self._on_done, on_progress=self._on_event)

    def _reset_run(self) -> None:
        self._paused = False
        self._total_files = 0
        self._done_files = 0
        self._scan_root = None
        self._last_files = []

    # ------------------------------------------------------------------ 进度事件

    def _on_event(self, event: subextract.ExtractEvent) -> None:
        if not self._busy:
            return
        stage = event.stage
        if stage == subextract.EVENT_SCAN_START:
            self.progress_label.setText("正在扫描目录…")
            self.progress_bar.setRange(0, 0)
        elif stage == subextract.EVENT_SCAN_DONE:
            self._total_files = event.total_files
            self._last_files = list(event.files)
            self._scan_root = self._scan_root or Path(
                self.dir_edit.text().strip() or "."
            ).expanduser()
            if event.total_files:
                self.progress_bar.setRange(0, event.total_files)
                self.progress_bar.setValue(0)
                self._build_pending_nodes(event.files)
                self.progress_label.setText(
                    f"找到 {event.total_files} 个 MKV，开始并发提取…"
                )
                self.summary.setText(f"正在提取 0/{event.total_files} 个 MKV…")
            else:
                self.progress_label.setText("没有找到 .mkv 文件")
                self.summary.setText("没有找到 .mkv 文件")
        elif stage == subextract.EVENT_FILE_START:
            node = self._nodes.get(str(event.path)) if event.path is not None else None
            if node is not None:
                self._mark_running(node)
            name = event.path.name if event.path is not None else ""
            self.progress_label.setText(
                f"正在提取：{name}（第 {event.done_files + 1}/{event.total_files} 个）"
            )
            self.summary.setText(
                f"正在提取 {event.done_files}/{event.total_files} 个 MKV · "
                f"已提取 {event.extracted} 条字幕"
            )
        elif stage == subextract.EVENT_STREAM:
            node = self._nodes.get(str(event.path)) if event.path is not None else None
            if node is not None and event.stream is not None:
                self._add_stream_child(node, event.stream)
                node.setExpanded(True)
        elif stage == subextract.EVENT_FILE_DONE:
            self._done_files = event.done_files
            if event.path is not None and event.result is not None:
                key = str(event.path)
                self._results[key] = event.result
                node = self._nodes.get(key)
                if node is None:
                    node = self._new_file_node(event.path)
                self._apply_file_result(node, event.result, self._scan_root or Path("."))
                node.setExpanded(True)
            if self._total_files:
                self.progress_bar.setValue(event.done_files)
            self.progress_label.setText(
                f"已完成 {event.done_files}/{event.total_files} 个 MKV · "
                f"成功 {event.extracted} 条，跳过 {event.skipped} 条，失败 {event.failed} 条"
            )
            self.summary.setText(self.progress_label.text())
        elif stage == subextract.EVENT_DONE:
            if self._total_files:
                self.progress_bar.setValue(self._total_files)
        if self._paused:
            self.progress_label.setText("已暂停")
            self.summary.setText(
                f"已暂停 · 已完成 {self._done_files}/{self._total_files} 个 MKV（点击「继续」恢复）"
            )

    def _toggle_pause(self) -> None:
        if not self._busy or self._control is None:
            return
        control = self._control
        if self._paused:
            control.resume()
            self._paused = False
            self.pause_btn.setText("暂停")
            self.progress_label.setText(
                f"正在提取：已完成 {self._done_files}/{self._total_files} 个 MKV"
            )
            self.summary.setText(f"正在提取 {self._done_files}/{self._total_files} 个 MKV…")
            self.console.write("已继续字幕提取。", "info")
        elif control.pause():
            self._paused = True
            self.pause_btn.setText("继续")
            self.progress_label.setText("已暂停")
            self.summary.setText(
                f"已暂停 · 已完成 {self._done_files}/{self._total_files} 个 MKV（点击「继续」恢复）"
            )
            self.console.write("已暂停字幕提取，点击「继续」恢复。", "warn")

    def _cancel(self) -> None:
        if not self._busy or self._control is None:
            return
        self._control.cancel()
        self._paused = False
        self.pause_btn.setEnabled(False)
        self.pause_btn.setText("暂停")
        self.cancel_btn.setEnabled(False)
        self.progress_label.setText("正在取消…")
        self.summary.setText("正在取消提取，等待正在处理的文件停止…")
        self.console.write("正在取消字幕提取…", "warn")

    def _on_done(self, report: subextract.ExtractReport) -> None:
        self._set_busy(False)
        self._report = report
        self.progress_row.setVisible(False)
        if report.missing_root:
            self.console.write(f"目录不存在：{report.root}", "error")
            self.summary.setText(f"目录不存在：{report.root}")
            return
        if report.error:
            self.console.write(report.error, "error")
            self.summary.setText("提取失败，详情见下方终端")
            return
        self._scan_root = report.root
        if report.files:
            self._remember()
        if report.cancelled:
            self._finalize_cancelled(report)
            for text, level in subextract.log_entries(report):
                self.console.write(text, level)
            self.summary.setText(report.summary())
            return
        self._fill_tree()
        for text, level in subextract.log_entries(report):
            self.console.write(text, level)
        text = report.summary()
        if report.extracted:
            text += " · 双击绿色成功行可打开输出所在目录"
        self.summary.setText(text)

    # ------------------------------------------------------------------ 结果树

    def _rel_text(self, path: Path, root: Path) -> str:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            return path.name

    def _new_file_node(self, path: Path) -> QTreeWidgetItem:
        node = QTreeWidgetItem(self.tree)
        node.setSizeHint(0, QSize(0, ROW_HEIGHT))
        root = self._scan_root or Path(".")
        node.setText(0, self._rel_text(path, root))
        node.setToolTip(0, str(path))
        self._nodes[str(path)] = node
        return node

    def _build_pending_nodes(self, files: list[Path]) -> None:
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            for path in files:
                node = self._new_file_node(path)
                node.setText(1, "—")
                node.setText(4, "等待中")
                node.setForeground(4, theme.qc("muted_ink"))
                node.setText(5, "—")
                node.setForeground(5, theme.qc("muted_ink"))
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)

    def _mark_running(self, node: QTreeWidgetItem) -> None:
        node.setForeground(4, theme.qc("ok"))
        node.setText(4, "提取中…")
        node.setForeground(5, theme.qc("muted_ink"))
        node.setText(5, "正在读取字幕流…")

    def _mark_cancelled(self, node: QTreeWidgetItem) -> None:
        node.takeChildren()
        node.setForeground(4, theme.qc("warn"))
        node.setText(4, "已取消")
        node.setForeground(5, theme.qc("muted_ink"))
        node.setText(5, "未处理（已取消提取）")
        node.setToolTip(5, "提取已取消，该文件未写出字幕")

    def _fill_tree(self) -> None:
        report = self._report
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            self._nodes.clear()
            if report is None:
                return
            self._scan_root = report.root
            if report.cancelled:
                done_keys = set()
                for file_result in report.files:
                    node = self._new_file_node(file_result.path)
                    self._apply_file_result(node, file_result, report.root)
                    done_keys.add(str(file_result.path))
                for path in self._last_files:
                    if str(path) in done_keys:
                        continue
                    node = self._new_file_node(path)
                    self._mark_cancelled(node)
            else:
                for file_result in report.files:
                    node = self._new_file_node(file_result.path)
                    self._apply_file_result(node, file_result, report.root)
            self.tree.expandAll()
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)

    def _finalize_cancelled(self, report: subextract.ExtractReport) -> None:
        root = report.root
        self._scan_root = root
        done_keys: set[str] = set()
        for file_result in report.files:
            key = str(file_result.path)
            done_keys.add(key)
            node = self._nodes.get(key)
            if node is None:
                node = self._new_file_node(file_result.path)
            self._apply_file_result(node, file_result, root)
            node.setExpanded(True)
        for path in self._last_files:
            key = str(path)
            if key in done_keys:
                continue
            node = self._nodes.get(key)
            if node is None:
                node = self._new_file_node(path)
            self._mark_cancelled(node)

    def _apply_file_result(
        self, node: QTreeWidgetItem, file_result: subextract.FileResult, root: Path
    ) -> None:
        node.takeChildren()
        node.setSizeHint(0, QSize(0, ROW_HEIGHT))
        node.setText(0, self._rel_text(file_result.path, root))
        node.setToolTip(0, str(file_result.path))

        streams = list(file_result.streams)
        real_streams = [item for item in streams if item.track_number]
        file_level = streams[0] if streams and not streams[0].track_number else None

        if file_level is not None:
            node.setText(1, "—" if file_result.error else "无字幕")
            node.setText(4, file_result.status_label)
            node.setText(5, file_level.reason or "跳过")
            node.setToolTip(5, file_level.reason or "跳过")
        else:
            node.setText(1, f"{len(real_streams)} 条字幕流" if real_streams else "无字幕")
            bits: list[str] = []
            if file_result.extracted:
                outputs = file_result.outputs
                if file_result.extracted == 1 and outputs:
                    bits.append(f"输出 {outputs[0].name}")
                else:
                    bits.append(f"输出 {file_result.extracted} 个")
            if file_result.skipped:
                bits.append(f"跳过 {file_result.skipped}")
            if file_result.failed:
                bits.append(f"失败 {file_result.failed}")
            node.setText(4, file_result.status_label)
            node.setText(5, " · ".join(bits) if bits else "—")
            tips = [str(file_result.path)]
            for stream in real_streams:
                if stream.status == subextract.STATUS_EXTRACTED and stream.target is not None:
                    tips.append(f"输出：{stream.target}")
                else:
                    tips.append(f"轨 #{stream.track_number} {stream.status_label}：{stream.reason}")
            node.setToolTip(5, "\n".join(tips))

        if file_result.failed:
            node.setForeground(4, theme.qc("bad"))
        elif file_result.extracted and not file_result.skipped:
            node.setForeground(4, theme.qc("ok"))
        elif file_result.extracted:
            node.setForeground(4, theme.qc("warn"))
        else:
            node.setForeground(4, theme.qc("warn" if not file_result.error else "bad"))
        if file_result.extracted:
            node.setForeground(5, theme.qc("text"))
        else:
            node.setForeground(5, theme.qc("muted_ink"))

        for stream in real_streams:
            self._add_stream_child(node, stream)

    def _add_stream_child(
        self, parent: QTreeWidgetItem, stream: subextract.StreamResult
    ) -> None:
        child = QTreeWidgetItem(parent)
        child.setSizeHint(0, QSize(0, ROW_HEIGHT))
        label = subextract.codec_label(stream.codec)
        if stream.track_number:
            child.setText(1, f"轨 #{stream.track_number} · {label}")
            detail = f"{stream.codec} · 轨 #{stream.track_number}"
            if stream.name:
                detail += f" · {stream.name}"
        else:
            child.setText(1, label)
            detail = stream.codec or label
        child.setToolTip(1, detail)
        child.setText(2, stream.lang_code or "—")
        raw_lang = stream.language.strip() if stream.language else "未标注"
        child.setToolTip(2, f"Language 元数据：{raw_lang} → {stream.lang_code}")
        child.setText(3, stream.ext or "—")
        child.setText(4, stream.status_label)
        status_color = {
            subextract.STATUS_EXTRACTED: "ok",
            subextract.STATUS_SKIPPED: "warn",
            subextract.STATUS_FAILED: "bad",
        }
        child.setForeground(4, theme.qc(status_color.get(stream.status, "idle")))
        if stream.status == subextract.STATUS_EXTRACTED and stream.target is not None:
            child.setText(5, stream.target.name)
            child.setToolTip(5, f"输出：{stream.target}\n双击打开所在目录")
            child.setForeground(5, theme.qc("text"))
            child.setData(0, Qt.ItemDataRole.UserRole, str(stream.target))
        else:
            if stream.target is not None:
                child.setText(5, f"{stream.target.name}：{stream.reason}")
                child.setToolTip(5, f"目标：{stream.target}\n{stream.reason}")
            else:
                child.setText(5, stream.reason or "—")
                child.setToolTip(5, stream.reason or "—")
            child.setForeground(5, theme.qc("muted_ink"))

    # ------------------------------------------------------------------ 交互 / 主题

    def _open_item(self, item: QTreeWidgetItem, _column: int) -> None:
        target = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(target, str) or not target:
            return
        folder = Path(target).parent
        if not folder.is_dir():
            self.console.write(f"目录不存在：{folder}", "error")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.console.write(f"打不开目录：{folder}", "error")
            return
        self.console.write(f"已打开输出目录：{folder}", "info")

    def open_root(self) -> None:
        folder = self.dir_edit.text().strip()
        if not folder:
            self.console.write("还没有选目录。", "warn")
            return
        target = Path(folder).expanduser()
        if not target.is_dir():
            self.console.write(f"目录不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后重铺结果树颜色；提取中不打断实时进度。"""
        if self._busy:
            return
        self._fill_tree()
