"""多语言字幕拆分工作台：选目录 → 预览方案 → 执行。

界面上刻意把「预览」和「执行」分成两步：拆分本身不动源文件，但会一次
生成几十上百个新文件，先看清楚每个文件会拆成哪几份、各自多少条，比事后
翻目录省事得多。

切分方式默认「自动」，理由是三种写法（按样式 / 按行 / 按分隔符）在文件里
其实能看出来：先试最安全的，拆不出两种语言再往下退。用户明确知道自己在
做什么时才手动选。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import lang, split
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import set_variant

MODE_CHOICES = (
    (split.MODE_AUTO, "自动（先样式，再按行，最后按分隔符）"),
    (split.MODE_STYLE, "按样式"),
    (split.MODE_LINE, "按行（\\N 换行）"),
    (split.MODE_INLINE, "按分隔符（|）"),
)


class SplitView(QWidget):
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
        self._scan: split.ScanResult | None = None
        self._tasks: list[Task] = []
        self._busy = False
        self._applied = False

        # --- 两个目录 ---
        self.dir_edit = QLineEdit(self)
        self.dir_edit.setPlaceholderText("字幕所在目录（.ass / .ssa / .srt / .vtt）")
        self.dir_edit.setText(cfg.split_dir)
        self.dir_edit.setCursorPosition(0)
        self.dir_edit.setClearButtonEnabled(True)

        self.out_edit = QLineEdit(self)
        self.out_edit.setPlaceholderText("留空 = 与源文件同目录")
        self.out_edit.setText(cfg.split_out_dir)
        self.out_edit.setCursorPosition(0)
        self.out_edit.setClearButtonEnabled(True)

        dir_browse = QPushButton("浏览…", self)
        dir_browse.clicked.connect(lambda: self._browse(self.dir_edit, "选择字幕目录"))
        out_browse = QPushButton("浏览…", self)
        out_browse.clicked.connect(lambda: self._browse(self.out_edit, "选择输出目录"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("字幕目录", self), 0, 0)
        grid.addWidget(self.dir_edit, 0, 1)
        grid.addWidget(dir_browse, 0, 2)
        grid.addWidget(QLabel("输出目录", self), 1, 0)
        grid.addWidget(self.out_edit, 1, 1)
        grid.addWidget(out_browse, 1, 2)
        grid.setColumnStretch(1, 1)

        # --- 动作条 ---
        self.recursive = QCheckBox("含子目录", self)
        self.recursive.setChecked(cfg.split_recursive)

        self.mode_box = QComboBox(self)
        for value, title in MODE_CHOICES:
            self.mode_box.addItem(title, value)
        index = self.mode_box.findData(cfg.split_mode)
        if index >= 0:
            self.mode_box.setCurrentIndex(index)

        self.scan_btn = QPushButton("扫描预览", self)
        self.scan_btn.setDefault(True)
        self.scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_btn.clicked.connect(self.scan_all)

        self.overwrite = QCheckBox("覆盖同名", self)
        self.overwrite.setToolTip("默认跳过已经存在的输出文件，宁可少写也不误伤")

        self.strip_fonts = QCheckBox("去掉内嵌字体", self)
        self.strip_fonts.setToolTip(
            "ASS 的 [Fonts] 段可能内嵌几 MB 字体；拆成 N 份就是 N 倍体积"
        )

        self.apply_btn = QPushButton("执行拆分", self)
        self.apply_btn.setEnabled(False)
        self.apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.apply_btn.clicked.connect(self.apply_now)
        set_variant(self.apply_btn, "primary")

        self.open_btn = QPushButton("打开输出目录", self)
        self.open_btn.clicked.connect(self.open_output)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.recursive)
        bar.addWidget(self.mode_box)
        bar.addSpacing(6)
        bar.addWidget(self.scan_btn)
        bar.addStretch(1)
        bar.addWidget(self.overwrite)
        bar.addWidget(self.strip_fonts)
        bar.addWidget(self.apply_btn)
        bar.addWidget(self.open_btn)

        self.hint = QLabel(
            "把一个多语言字幕拆成每种语言一份：原文件不动，语言标记沿用源文件（.scjp → .sc / .jp）。"
            "输出目录留空时写在源文件旁边。",
            self,
        )
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)

        # --- 预览表 ---
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("plan")
        self.table.setHorizontalHeaderLabels(["文件", "方式", "语言", "输出"])
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 84)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 210)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        self.table.setColumnWidth(3, 250)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.summary = QLabel("尚未扫描", self)
        self.summary.setProperty("role", "hint")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addLayout(grid)
        layout.addLayout(bar)
        layout.addWidget(self.hint)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.summary)

    # ------------------------------------------------------------------ 目录

    def _browse(self, edit: QLineEdit, title: str) -> None:
        current = edit.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            edit.setText(chosen)

    # ------------------------------------------------------------------ 命令

    def _mode(self) -> str:
        return self.mode_box.currentData()

    def _argv(self, verb: str) -> list[str]:
        argv = ["split", verb, self.dir_edit.text().strip()]
        if self.recursive.isChecked():
            argv.append("-r")
        argv += ["--mode", self._mode()]
        out = self.out_edit.text().strip()
        if out:
            argv += ["--out", out]
        if verb == "run":
            if self.overwrite.isChecked():
                argv.append("--overwrite")
            if self.strip_fonts.isChecked():
                argv.append("--strip-fonts")
            argv.append("--yes")
        return argv

    def _output_root(self) -> Path | None:
        text = self.out_edit.text().strip()
        return Path(text) if text else None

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
            self.scan_btn, self.apply_btn, self.recursive,
            self.mode_box, self.overwrite, self.strip_fonts,
        ):
            widget.setEnabled(not busy)
        if not busy:
            self.apply_btn.setEnabled(bool(self._scan and self._scan.ready))

    # ------------------------------------------------------------------ 扫描

    def scan_all(self) -> None:
        if self._busy:
            return
        folder = self.dir_edit.text().strip()
        if not folder:
            self.console.write("请先选择字幕目录。", "error")
            self.summary.setText("还没选目录")
            return

        self.console.echo(self._argv("scan"))
        self._applied = False
        self._scan = None
        self._set_busy(True)
        self.summary.setText("正在读取字幕文件…")
        self.table.setRowCount(0)

        mode = self._mode()
        recursive = self.recursive.isChecked()
        out_root = self._output_root()

        def work() -> split.ScanResult:
            return split.scan(folder, recursive=recursive, mode=mode, out_dir=out_root)

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, result: split.ScanResult) -> None:
        self._set_busy(False)
        self._scan = result

        if not result.root.is_dir():
            self.console.write(f"目录不存在：{result.root}", "error")
            self.summary.setText("字幕目录不存在")
            return
        if not result.plans:
            self.console.write("目录里没有 .ass / .ssa / .srt / .vtt 字幕文件。", "error")
            if not self.recursive.isChecked():
                self.console.write("提示：字幕可能在子目录里，勾选「含子目录」后重试。", "warn")
            self.summary.setText("没有找到字幕文件")
            return

        self._fill_table()
        self._remember_dirs()
        for plan in result.plans:
            if plan.error:
                self.console.write(f"{plan.source.name}：{plan.error}", "error")
        self.console.write(
            f"扫描完成：{len(result.plans)} 个文件，{len(result.ready)} 个可拆分",
            "ok" if result.ready else "warn",
        )
        for plan in result.ready[:3]:
            self.console.write(f"  {plan.source.name} → {plan.summary()}", "info")
        if len(result.ready) > 3:
            self.console.write(f"  ... 其余 {len(result.ready) - 3} 个见上表", "info")
        if result.ready:
            modes = {split.MODE_LABELS.get(p.mode, p.mode) for p in result.ready}
            self.console.write(f"切分方式：{'、'.join(sorted(modes))}", "info")

        self.summary.setText(result.summary())
        self.apply_btn.setEnabled(bool(result.ready))

    # ------------------------------------------------------------------ 执行

    def apply_now(self) -> None:
        if self._busy or self._scan is None:
            return
        result = self._scan
        if not result.ready:
            self.console.write("没有可执行的拆分方案。", "warn")
            return

        count = result.outputs
        where = str(self._output_root() or result.root)
        answer = QMessageBox.question(
            self,
            "确认拆分",
            f"将为 {len(result.ready)} 个字幕文件生成 {count} 份单语文件。\n\n"
            f"输出位置：{where}\n"
            f"源文件不会被修改。\n\n"
            + ("同名文件会被覆盖。" if self.overwrite.isChecked() else "已存在的同名文件会跳过。"),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return

        self.console.echo(self._argv("run"))
        self._set_busy(True)

        try:
            written = split.apply(
                result,
                self.console.write,
                overwrite=self.overwrite.isChecked(),
                strip_fonts=self.strip_fonts.isChecked(),
            )
        except Exception as exc:  # noqa: BLE001 - 界面不能因为写盘失败就崩
            self._set_busy(False)
            self.console.write(f"拆分失败：{type(exc).__name__}: {exc}", "error")
            return

        self._applied = True
        self._set_busy(False)
        tail = ""
        if written.skipped:
            tail += f"，跳过 {len(written.skipped)} 份（已存在）"
        if written.failed:
            tail += f"，失败 {len(written.failed)} 份"
        self.console.write(
            f"{written.state}：写入 {len(written.written)} 份{tail}",
            "ok" if written.written and not written.failed else "warn",
        )
        self._fill_table()
        self.summary.setText(f"{self._scan.summary()} · 已写入 {len(written.written)} 份")
        self.apply_btn.setEnabled(False)

    def open_output(self) -> None:
        target = self._output_root()
        if target is None:
            folder = self.dir_edit.text().strip()
            if not folder:
                self.console.write("还没有选目录。", "warn")
                return
            target = Path(folder)
        if not target.is_dir():
            self.console.write(f"目录不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # ------------------------------------------------------------------ 呈现

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        result = self._scan
        if result is None:
            return
        for plan in result.plans:
            row = self.table.rowCount()
            self.table.insertRow(row)

            name = QTableWidgetItem(plan.source.name)
            name.setToolTip(str(plan.source))

            mode = QTableWidgetItem(split.MODE_LABELS.get(plan.mode, plan.mode))
            if not plan.ok:
                mode.setForeground(theme.qc("idle"))

            if plan.ok:
                detail = " · ".join(
                    f"{lang.label(group.lang)} {group.count}"
                    for group in plan.groups
                )
                languages = QTableWidgetItem(detail)
                # 输出列只写出「后缀差异」，完整路径放 tooltip——文件名本身太长
                targets = QTableWidgetItem(
                    "  ".join(
                        group.badge + group.target.suffix
                        + ("（合并）" if group.duplicate else "")
                        for group in plan.groups
                    )
                )
                languages.setForeground(theme.qc("ok"))
                if self._applied:
                    targets.setForeground(theme.qc("applied"))
                if any(group.conflict for group in plan.groups):
                    targets.setForeground(theme.qc("bad"))
                targets.setToolTip(
                    "\n".join(
                        str(g.target)
                        + (f"（与 {g.duplicate} 的同语言输出一致，自动合并）" if g.duplicate else "")
                        + (f"（{g.conflict}）" if g.conflict else "")
                        for g in plan.groups
                    )
                )
            else:
                note = plan.error or plan.summary()
                languages = QTableWidgetItem(note)
                languages.setForeground(theme.qc("bad") if plan.error else theme.qc("idle"))
                languages.setToolTip(note)
                targets = QTableWidgetItem("—")
                targets.setForeground(theme.qc("muted_ink"))

            for column, item in enumerate((name, mode, languages, targets)):
                self.table.setItem(row, column, item)

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：重铺预览表的行颜色。"""
        self._fill_table()

    def _remember_dirs(self) -> None:
        self.cfg.split_dir = self.dir_edit.text().strip()
        self.cfg.split_out_dir = self.out_edit.text().strip()
        self.cfg.split_recursive = self.recursive.isChecked()
        self.cfg.split_mode = self._mode()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def is_busy(self) -> bool:
        return self._busy
