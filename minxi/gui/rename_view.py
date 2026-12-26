"""字幕预配工作台（夜航 · 剪辑台布局）：两个目录 → 扫描 → AI 匹配 → 执行改名。

流程固定为四步，按钮顺序就是操作顺序：
  1. 选字幕目录（收常见外挂字幕格式：.ass / .ssa / .srt / .vtt / ...）
  2. 选视频目录（只收 .mkv）
  3. 扫描全部：两侧目录各扫一遍，并先做确定性规则预配
  4. AI 匹配：只把规则没配上的待定项交给在线大模型

扫描之所以顺手把规则配对跑完，是因为规则是免费的、结果可复现；
界面上先看到「绝大多数已经对上了」，剩下的才值得花钱问模型。

页面同时把进度整理成运行步骤信号（run_changed），交给右侧「本次运行」面板显示。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..cli.main import run as run_command
from ..core import config as config_mod
from ..core import execute, llm, pipeline
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import FieldBox, MetricStrip, StatusDelegate, legend_chip, set_variant

COL_STATUS = 86
COL_REASON = 158


class RenameView(QWidget):
    settings_requested = Signal()
    run_changed = Signal(object)

    SUB_EXTS: tuple[str, ...] = pipeline.DEFAULT_SUB_EXTS
    VIDEO_EXTS: tuple[str, ...] = pipeline.DEFAULT_VIDEO_EXTS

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
        self._run: pipeline.MatchRun | None = None
        self._tasks: list[Task] = []
        self._busy = False
        self._applied = False
        self._applied_count = 0
        self._stage = ""
        self._counts = {"rule": 0, "ai": 0, "pending": 0}

        # --- 两个目录 ---
        self.sub_edit = QLineEdit(self)
        self.sub_edit.setPlaceholderText("字幕所在目录（.ass / .srt / .vtt 等常见字幕格式）")
        self.sub_edit.setText(cfg.match_sub_dir)
        self.sub_edit.setCursorPosition(0)

        self.video_edit = QLineEdit(self)
        self.video_edit.setPlaceholderText("视频所在目录（只扫描 .mkv）")
        self.video_edit.setText(cfg.match_video_dir)
        self.video_edit.setCursorPosition(0)

        sub_browse = QPushButton("浏览…", self)
        sub_browse.clicked.connect(lambda: self._browse(self.sub_edit, "选择字幕目录"))
        video_browse = QPushButton("浏览…", self)
        video_browse.clicked.connect(lambda: self._browse(self.video_edit, "选择视频目录"))

        sub_field = FieldBox(self.sub_edit, sub_browse, self)
        video_field = FieldBox(self.video_edit, video_browse, self)

        sub_col = self._field_column("字幕目录", "常见字幕格式", sub_field)
        video_col = self._field_column("视频目录", "只收 .mkv", video_field)

        paths_card = QFrame(self)
        paths_card.setObjectName("card")
        paths_layout = QHBoxLayout(paths_card)
        paths_layout.setContentsMargins(12, 12, 12, 12)
        paths_layout.setSpacing(12)
        paths_layout.addWidget(sub_col, 1)
        paths_layout.addWidget(video_col, 1)

        # --- 指标条：紧凑样式，嵌入动作条中间 ---
        self.metrics = MetricStrip(
            [("subs", "字幕"), ("videos", "视频"), ("paired", "已配"), ("pending", "待定")],
            self,
            compact=True,
        )

        # --- 动作条 ---
        self.recursive = QCheckBox("含子目录", self)
        self.recursive.setChecked(cfg.match_recursive)

        self.scan_btn = QPushButton("扫描全部", self)
        self.scan_btn.setDefault(True)
        self.scan_btn.clicked.connect(self.scan_all)

        self.ai_btn = QPushButton("AI 匹配", self)
        self.ai_btn.setToolTip("把规则没配上的待定项交给在线大模型判断")
        self.ai_btn.clicked.connect(self.ai_match)

        self.apply_btn = QPushButton("执行改名  →", self)
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self.apply_now)
        set_variant(self.apply_btn, "primary")

        self.undo_btn = QPushButton("撤销上次", self)
        self.undo_btn.clicked.connect(self.undo_last)
        set_variant(self.undo_btn, "ghost")

        for button in (self.scan_btn, self.ai_btn, self.apply_btn, self.undo_btn):
            button.setCursor(Qt.CursorShape.PointingHandCursor)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        bar.addWidget(self.recursive)
        bar.addSpacing(6)
        bar.addWidget(self.scan_btn)
        bar.addWidget(self.ai_btn)
        bar.addStretch(1)
        bar.addWidget(self.metrics, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addStretch(1)
        bar.addWidget(self.undo_btn)
        bar.addWidget(self.apply_btn)

        hint = QLabel(
            f"字幕目录收 {' / '.join(self.SUB_EXTS)}，目标名沿用原字幕扩展名；",
            self,
        )
        hint.setProperty("role", "hint")
        hint.setFont(theme.ui_font(12))
        hint.setWordWrap(True)
        hint.setContentsMargins(2, 9, 2, 10)

        # --- 预览表面板 ---
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("plan")
        self.table.setHorizontalHeaderLabels(["来源", "字幕文件", "目标文件名", "依据"])
        self.table.setFrameShape(QFrame.Shape.NoFrame)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setMinimumSectionSize(38)
        self.table.setItemDelegateForColumn(0, StatusDelegate(self.table))

        header = self.table.horizontalHeader()
        header.setFixedHeight(31)
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        for column in range(4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, COL_STATUS)
        self.table.setColumnWidth(3, COL_REASON)

        panel_bar = QWidget(self)
        panel_bar.setObjectName("panelBar")
        panel_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        panel_bar.setFixedHeight(34)
        panel_title = QLabel("配对预览", panel_bar)
        panel_title.setObjectName("panelTitle")
        self.count_label = QLabel("0 条", panel_bar)
        self.count_label.setObjectName("panelCount")
        self.legend_rule = legend_chip(theme.TEAL, "规则 0")
        self.legend_ai = legend_chip(theme.BLUE, "AI 0")
        self.legend_wait = legend_chip(theme.AMBER, "待定 0")
        bar_layout = QHBoxLayout(panel_bar)
        bar_layout.setContentsMargins(12, 0, 12, 0)
        bar_layout.setSpacing(8)
        bar_layout.addWidget(panel_title)
        bar_layout.addWidget(self.count_label)
        bar_layout.addStretch(1)
        bar_layout.addWidget(self.legend_rule)
        bar_layout.addSpacing(5)
        bar_layout.addWidget(self.legend_ai)
        bar_layout.addSpacing(5)
        bar_layout.addWidget(self.legend_wait)

        footer = QWidget(self)
        footer.setObjectName("tableFoot")
        footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        footer.setFixedHeight(32)
        self.summary = QLabel("尚未扫描", footer)
        self.summary.setObjectName("summaryText")
        self.summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary.setWordWrap(False)
        foot_note = QLabel("待定项不会被执行改名", footer)
        foot_note.setObjectName("footNote")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 0, 12, 0)
        footer_layout.setSpacing(10)
        footer_layout.addWidget(self.summary, 1)
        footer_layout.addWidget(foot_note, 0)

        panel = QFrame(self)
        panel.setObjectName("tablePanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(1, 1, 1, 1)
        panel_layout.setSpacing(0)
        panel_layout.addWidget(panel_bar)
        panel_layout.addWidget(self.table, 1)
        panel_layout.addWidget(footer)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(0)
        layout.addWidget(paths_card)
        layout.addSpacing(12)
        layout.addLayout(bar)
        layout.addWidget(hint)
        layout.addWidget(panel, 1)

        self._emit_run()

    def _field_column(self, caption: str, badge: str, field: FieldBox) -> QWidget:
        column = QWidget(self)
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(6)

        label = QLabel(caption, column)
        label.setObjectName("fieldCaption")
        ext = QLabel(badge, column)
        ext.setObjectName("extBadge")
        caption_row = QHBoxLayout()
        caption_row.setContentsMargins(0, 0, 0, 0)
        caption_row.setSpacing(6)
        caption_row.addWidget(label)
        caption_row.addStretch(1)
        caption_row.addWidget(ext)

        column_layout.addLayout(caption_row)
        column_layout.addWidget(field)
        return column

    # ------------------------------------------------------------------ 布局

    def resizeEvent(self, event):  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        QTimer.singleShot(0, self._relayout_table)

    def _relayout_table(self) -> None:
        width = self.table.width()
        if width <= 0:
            return
        avail = max(240, width - COL_STATUS - COL_REASON)
        col_src = max(110, int(avail * 0.42))
        col_tgt = max(130, avail - col_src)
        self.table.setColumnWidth(0, COL_STATUS)
        self.table.setColumnWidth(1, col_src)
        self.table.setColumnWidth(2, col_tgt)
        self.table.setColumnWidth(3, COL_REASON)
        self._fit_rows()

    def _fit_rows(self) -> None:
        rows = self.table.rowCount()
        header = self.table.verticalHeader()
        if rows <= 0 or rows > 14:
            header.setDefaultSectionSize(42)
            return
        avail = self.table.viewport().height()
        if avail <= 0:
            return
        height = max(40, min(56, avail // rows))
        if header.defaultSectionSize() != height:
            header.setDefaultSectionSize(height)

    # ------------------------------------------------------------------ 目录

    def _browse(self, edit: QLineEdit, title: str) -> None:
        current = edit.text().strip()
        if current and Path(current).is_dir():
            start = current
        elif Path.home().is_dir():
            start = str(Path.home())
        else:
            start = ""
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            edit.setText(chosen)

    # ------------------------------------------------------------------ 命令

    @staticmethod
    def _ext_arg(exts: tuple[str, ...]) -> str:
        """命令行 ``--ext`` 用不带点的逗号列表。"""
        return ",".join(ext.lstrip(".") for ext in exts)

    def _scan_argv(self, path: str, exts: tuple[str, ...]) -> list[str]:
        argv = ["rename", "scan", path]
        if self.recursive.isChecked():
            argv.append("-r")
        argv += ["--ext", self._ext_arg(exts)]
        return argv

    def _match_argv(self, *, ai: bool, apply: bool = False) -> list[str]:
        argv = [
            "rename",
            "match",
            self.sub_edit.text().strip(),
            "--video-dir",
            self.video_edit.text().strip(),
        ]
        if self.recursive.isChecked():
            argv.append("-r")
        argv += [
            "--ext", self._ext_arg(self.SUB_EXTS),
            "--video-ext", self._ext_arg(self.VIDEO_EXTS),
        ]
        if ai:
            argv.append("--llm")
        if apply:
            argv += ["--apply", "--yes"]
        return argv

    def _llm_config(self) -> llm.LlmConfig:
        return llm.LlmConfig(
            base_url=self.cfg.llm_base_url,
            model=self.cfg.llm_model,
            api_key=llm.resolve_key(self.cfg.llm_api_key),
            max_items=self.cfg.llm_max_items,
        )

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
        if not busy:
            self._stage = ""
        self.scan_btn.setEnabled(not busy)
        self.ai_btn.setEnabled(not busy)
        self.recursive.setEnabled(not busy)
        self.undo_btn.setEnabled(not busy)
        self.apply_btn.setEnabled(not busy and self._can_apply())
        self._emit_run()

    def _can_apply(self) -> bool:
        run = self._run
        return bool(
            run
            and run.result.pairs
            and not run.result.conflicts
            and not self._applied
        )

    # ------------------------------------------------------------------ 扫描

    def scan_all(self) -> None:
        if self._busy:
            return
        sub = self.sub_edit.text().strip()
        video = self.video_edit.text().strip()
        if not sub or not video:
            self.console.write("请先分别选择字幕目录和视频目录。", "error")
            self.summary.setText("还没选全两个目录")
            return

        self.console.echo(self._scan_argv(sub, self.SUB_EXTS))
        self.console.echo(self._scan_argv(video, self.VIDEO_EXTS))
        self._applied = False
        self._applied_count = 0
        self._run = None
        self._stage = "scan"
        self._set_busy(True)
        self.summary.setText("正在扫描两个目录…")
        self._update_metrics()
        self._update_legend()

        def work() -> pipeline.MatchRun:
            run = pipeline.scan_inputs(
                sub,
                video,
                recursive=self.recursive.isChecked(),
                sub_exts=self.SUB_EXTS,
                video_exts=self.VIDEO_EXTS,
            )
            if run.sub_missing or run.video_missing:
                return run
            return pipeline.pair(run, policy="auto")

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, run: pipeline.MatchRun) -> None:
        self._run = run
        self._set_busy(False)

        if run.sub_missing:
            self.console.write(f"字幕目录不存在：{run.sub_root}", "error")
            self.summary.setText("字幕目录不存在")
            self._update_metrics()
            self._emit_run()
            return
        if run.video_missing:
            self.console.write(f"视频目录不存在：{run.video_root}", "error")
            self.summary.setText("视频目录不存在")
            self._update_metrics()
            self._emit_run()
            return

        self._fill_table()
        sub_kinds = self._ext_counts(run.subs)
        video_kinds = self._ext_counts(run.videos)
        sub_desc = f"字幕 {len(run.subs)} 个" + (f"（{sub_kinds}）" if sub_kinds else "")
        video_desc = f"视频 {len(run.videos)} 个" + (f"（{video_kinds}）" if video_kinds else "")
        self.console.write(f"扫描完成：{sub_desc} · {video_desc}", "ok")
        if not run.subs:
            self.console.write(
                f"字幕目录里没有支持的扩展名字幕文件（{' / '.join(self.SUB_EXTS)}）。",
                "error",
            )
            hint = self._subdir_hint(run.sub_root, self.SUB_EXTS)
            if hint:
                self.console.write(hint, "warn")
            self.summary.setText("字幕目录里没有支持的字幕文件")
            return
        if not run.videos:
            self.console.write("视频目录里没有 .mkv 文件。", "error")
            hint = self._subdir_hint(run.video_root, self.VIDEO_EXTS)
            if hint:
                self.console.write(hint, "warn")
            self.summary.setText("视频目录里没有 .mkv 文件")
            return

        self.console.write(
            f"规则预配 {run.paired} 条，待定 {run.pending} 条", "ok" if run.paired else "warn"
        )
        if run.pending:
            self.console.write("待定项可以点「AI 匹配」交给在线大模型判断。", "info")
        for conflict in run.result.conflicts:
            self.console.write(f"冲突：{conflict}", "error")

        self._remember_dirs()
        self._refresh_summary()
        self._set_busy(False)

    # ------------------------------------------------------------------ AI

    def ai_match(self) -> None:
        if self._busy:
            return
        run = self._run
        if run is None:
            self.console.write("先点「扫描全部」，确认两侧文件都在。", "warn")
            return
        if not run.pending:
            self.console.write("规则已经全部配上，无需调用模型（也就不用花钱）。", "ok")
            self.summary.setText(f"{run.summary()} · 无需 AI")
            return

        cfg = self._llm_config()
        if not cfg.ready:
            answer = QMessageBox.question(
                self,
                "需要先配置在线 AI 服务",
                "「AI 匹配」要调用在线大模型判断字幕与视频的对应关系，"
                "现在还没有配置接口地址或 API Key。\n\n要现在去「设置」里填写吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.settings_requested.emit()
            return

        self.console.echo(self._match_argv(ai=True))
        self._stage = "ai"
        self._set_busy(True)
        self.summary.setText(f"正在请求 {cfg.model} 判断 {run.pending} 条待定项…")

        def work() -> pipeline.MatchRun:
            return pipeline.pair(run, policy="auto", llm_cfg=cfg)

        self._start_task(work, self._on_paired)

    def _on_paired(self, run: pipeline.MatchRun) -> None:
        self._run = run
        self._set_busy(False)
        self._fill_table()
        self._refresh_summary()

        if run.llm_status == "失败":
            self.console.write(f"AI 匹配失败：{run.llm_detail}", "error")
            self.console.write("规则结果已保留，待定项仍可人工核对。", "warn")
            return
        if run.llm_status == "未配置":
            self.console.write("未配置 API Key，AI 匹配未执行。", "error")
            return
        if run.llm_status == "无需调用":
            self.console.write("规则已经全部配上，这次没有消耗模型调用。", "ok")
            return
        if run.llm_status == "无候选":
            self.console.write("没有剩余视频可供模型选择，待定项需要人工处理。", "warn")
            return

        self.console.write(
            f"AI 匹配完成（{'命中缓存' if run.llm_status == '缓存' else '在线调用'}）："
            f"补配 {run.llm_added} 条，仍待定 {run.pending} 条",
            "ok" if run.llm_added else "warn",
        )

    # ------------------------------------------------------------------ 执行

    def apply_now(self) -> None:
        if self._busy or self._run is None:
            return
        run = self._run
        if not run.result.pairs:
            self.console.write("还没有可执行的配对结果。", "warn")
            return
        if run.result.conflicts:
            self.console.write("存在冲突，先处理后再执行。", "error")
            return

        pairs = [(p.sub.path, p.target) for p in run.result.pairs]

        mode = self._ask_apply_mode(len(pairs))
        if mode is None:
            return

        problems = execute.precheck(pairs, mode)
        if problems:
            for problem in problems[:10]:
                self.console.write(problem, "error")
            QMessageBox.warning(
                self,
                "执行前检查未通过",
                "发现以下问题，未执行任何改名：\n\n" + "\n".join(problems[:10]),
            )
            return

        label = execute.MODE_LABELS.get(mode, mode)
        self.console.write(
            f"$ # 执行界面中确认的计划（{len(pairs)} 项，{label}模式）", "cmd"
        )
        result = execute.apply(pairs, self.console.write, mode)
        if result.state != "已完成":
            self.console.write(f"执行未完成：{result.state}", "error")
            self.summary.setText(f"执行未完成：{result.state}")
            return

        self._applied = True
        self._applied_count = result.done
        tail = "原字幕已保留" if mode == execute.MODE_COPY else "原字幕已从字幕目录移走"
        self.console.write(
            f"完成 {result.done} 个文件（{label}，{tail}），"
            f"日志 {result.journal_id}；撤销：minxi rename undo",
            "ok",
        )
        self._fill_table()
        self._refresh_summary()
        self._set_busy(False)

    def _ask_apply_mode(self, count: int) -> str | None:
        """执行前问清楚：原字幕文件要删掉（移动）还是留着（复制）。

        这是个不可逆的选择点，而且两边后果差别很大：移动之后字幕目录是空的，
        复制则会在两个目录各留一份。所以不设默认回车键，必须明确点一个。
        """
        run = self._run
        box = QMessageBox(self)
        box.setWindowTitle("确认改名")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"将把 {count} 个字幕文件改成与视频同名。")
        detail = (
            f"字幕目录：{run.sub_root}\n"
            f"视频目录：{run.video_root}\n\n"
            "是否需要删除原有字幕文件？"
        )
        if run.pending:
            detail += f"\n（另有 {run.pending} 条待定项，这次不会被改动）"
        box.setInformativeText(detail)

        move_btn = box.addButton("删除原字幕（移动）", QMessageBox.ButtonRole.DestructiveRole)
        copy_btn = box.addButton("保留原字幕（复制）", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        move_btn.setToolTip("字幕移到视频目录，字幕目录将不再保留这些文件")
        copy_btn.setToolTip("字幕复制到视频目录，字幕目录仍保留一份")
        box.setDefaultButton(cancel_btn)
        box.exec()

        clicked = box.clickedButton()
        if clicked is move_btn:
            return execute.MODE_MOVE
        if clicked is copy_btn:
            return execute.MODE_COPY
        return None

    def undo_last(self) -> None:
        if self._busy:
            return
        self.console.echo(["rename", "undo"])
        try:
            code = run_command(["rename", "undo"], self.console.write)
        except SystemExit:
            return
        if code == 0:
            self._run = None
            self._applied = False
            self._applied_count = 0
            self.table.setRowCount(0)
            self.summary.setText("已撤销上一次改名，请重新扫描确认现状")
            self._update_metrics()
            self._update_legend()
            self._emit_run()
        self._set_busy(False)

    # ------------------------------------------------------------------ 呈现

    def _fill_table(self) -> None:
        run = self._run
        self.table.setRowCount(0)
        counts = {"rule": 0, "ai": 0, "pending": 0}
        if run is None:
            self._counts = counts
            self._update_metrics()
            self._update_legend()
            self._emit_run()
            return

        for pair in run.result.pairs:
            if pair.by_llm:
                counts["ai"] += 1
            else:
                counts["rule"] += 1
            if self._applied:
                status, color = "已改名", theme.qc("applied")
            elif pair.by_llm:
                status, color = "AI", theme.qc("ai")
            else:
                status, color = "规则", theme.qc("rule")
            self._add_row(status, color, pair.sub.path, pair.target, pair.reason)

        for path, reason in run.result.unmatched:
            counts["pending"] += 1
            self._add_row("待定", theme.qc("pending"), path, None, reason, pending=True)

        self._counts = counts
        self._relayout_table()
        self._update_metrics()
        self._update_legend()
        self._emit_run()

    def _add_row(
        self,
        status: str,
        color: QColor,
        sub: Path,
        target: Path | None,
        reason: str,
        *,
        pending: bool = False,
    ) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)

        mono = theme.ui_font(12, mono=True)
        sans = theme.ui_font(12)

        status_item = QTableWidgetItem(status)
        status_item.setForeground(color)
        status_item.setToolTip(reason)

        sub_item = QTableWidgetItem(sub.name)
        sub_item.setFont(mono)
        sub_item.setForeground(theme.qc("src"))
        sub_item.setToolTip(str(sub))

        target_item = QTableWidgetItem(target.name if target else "—")
        target_item.setFont(mono)
        if target:
            target_item.setForeground(theme.qc("tgt"))
            target_item.setToolTip(str(target))
        else:
            target_item.setForeground(theme.qc("tgt_empty"))

        reason_item = QTableWidgetItem(reason)
        reason_item.setFont(sans)
        reason_item.setForeground(theme.qc("why"))
        reason_item.setToolTip(reason)

        items = (status_item, sub_item, target_item, reason_item)
        if pending:
            pending_bg = theme.qc("pending_bg")
            for item in items:
                item.setBackground(pending_bg)
        for column, item in enumerate(items):
            self.table.setItem(row, column, item)

    def _update_metrics(self) -> None:
        run = self._run
        if run is None:
            for key in ("subs", "videos", "paired", "pending"):
                self.metrics.set_value(key, "—", "dim")
            return
        self.metrics.set_value("subs", f"{len(run.subs):02d}")
        self.metrics.set_value("videos", f"{len(run.videos):02d}")
        self.metrics.set_value(
            "paired", f"{run.paired:02d}", "ok" if run.paired else "dim"
        )
        self.metrics.set_value(
            "pending",
            f"{run.pending:02d}",
            "wait" if run.pending else "dim",
        )

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：按当前令牌把预览表的颜色重铺一遍。"""
        self._fill_table()

    def _update_legend(self) -> None:
        counts = self._counts if self._run is not None else {"rule": 0, "ai": 0, "pending": 0}
        total = counts["rule"] + counts["ai"] + counts["pending"]
        self.count_label.setText(f"{total} 条")
        self.legend_rule.setText(
            f"<span style='color:{theme.TEAL}; font-size:11px'>●</span>&nbsp;规则 {counts['rule']}"
        )
        self.legend_ai.setText(
            f"<span style='color:{theme.BLUE}; font-size:11px'>●</span>&nbsp;AI {counts['ai']}"
        )
        self.legend_wait.setText(
            f"<span style='color:{theme.AMBER}; font-size:11px'>●</span>&nbsp;待定 {counts['pending']}"
        )

    # ------------------------------------------------------------------ 运行步骤

    def run_state(self) -> dict:
        run = self._run
        if run is None:
            note = "正在扫描…" if (self._busy and self._stage == "scan") else "等待扫描"
        elif self._applied:
            note = "已执行，可撤销"
        else:
            note = "只读预演，尚未落盘"
        return {"steps": self._run_steps(), "note": note}

    def _emit_run(self) -> None:
        self.run_changed.emit(self.run_state())

    def _run_steps(self) -> list[dict]:
        run = self._run
        stage = self._stage if self._busy else ""
        if run is None:
            if stage == "scan":
                first = {
                    "title": "扫描目录",
                    "detail": "正在扫描两个目录…",
                    "tone": "running",
                    "tag": "进行中",
                }
            else:
                first = {
                    "title": "扫描目录",
                    "detail": "选好两侧目录后扫描",
                    "tone": "idle",
                    "tag": "未开始",
                }
            return [
                first,
                {"title": "规则预配", "detail": "命中 — 条", "tone": "idle", "tag": "未开始"},
                {"title": "AI 匹配", "detail": "补配 — 条", "tone": "idle", "tag": "未开始"},
                {"title": "待定项", "detail": "—", "tone": "idle", "tag": "未开始"},
                {"title": "执行改名", "detail": "—", "tone": "idle", "tag": "未开始"},
            ]

        rules = sum(1 for p in run.result.pairs if not p.by_llm)
        ai = sum(1 for p in run.result.pairs if p.by_llm)
        paired = run.paired
        pending = run.pending

        step1 = {
            "title": "扫描目录",
            "detail": f"字幕 {len(run.subs)} · 视频 {len(run.videos)}",
            "tone": "done",
            "tag": "完成",
        }

        if rules > 0:
            step2 = {
                "title": "规则预配",
                "detail": f"命中 {rules} 条",
                "tone": "done",
                "tag": "完成",
            }
        elif ai > 0 or run.llm_status in {"在线", "缓存"}:
            step2 = {
                "title": "规则预配",
                "detail": "未命中，已交 AI 判断",
                "tone": "attention",
                "tag": "跳过",
            }
        else:
            step2 = {
                "title": "规则预配",
                "detail": "未命中",
                "tone": "attention",
                "tag": "待处理",
            }

        if stage == "ai":
            step3 = {
                "title": "AI 匹配",
                "detail": "正在请求模型…",
                "tone": "running",
                "tag": "进行中",
            }
        elif ai > 0:
            step3 = {
                "title": "AI 匹配",
                "detail": f"补配 {ai} 条",
                "tone": "done",
                "tag": "完成",
            }
        elif pending == 0:
            step3 = {
                "title": "AI 匹配",
                "detail": "无需调用",
                "tone": "done",
                "tag": "完成",
            }
        elif run.llm_status == "失败":
            step3 = {
                "title": "AI 匹配",
                "detail": "调用失败，结果已保留",
                "tone": "attention",
                "tag": "失败",
            }
        else:
            step3 = {
                "title": "AI 匹配",
                "detail": "待定项可交模型",
                "tone": "idle",
                "tag": "未开始",
            }

        if pending == 0:
            step4 = {
                "title": "待定项",
                "detail": "无待定项",
                "tone": "done",
                "tag": "正常",
            }
        else:
            step4 = {
                "title": "待定项",
                "detail": f"{pending} 条需人工核对",
                "tone": "attention",
                "tag": "待处理",
            }

        if self._applied:
            done = self._applied_count or paired
            step5 = {
                "title": "执行改名",
                "detail": f"已改名 {done} 条，可撤销",
                "tone": "done",
                "tag": "完成",
            }
        elif paired > 0:
            step5 = {
                "title": "执行改名",
                "detail": f"{paired} 条可执行",
                "tone": "idle",
                "tag": "未开始",
            }
        else:
            step5 = {
                "title": "执行改名",
                "detail": "—",
                "tone": "idle",
                "tag": "未开始",
            }

        return [step1, step2, step3, step4, step5]

    @staticmethod
    def _ext_counts(paths: list[Path]) -> str:
        """把一批文件按扩展名计数，写成 ``.ass 4 · .srt 2`` 给终端看。"""
        counts: dict[str, int] = {}
        for path in paths:
            key = path.suffix.lower() or "(无后缀)"
            counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return " · ".join(f"{ext} {count}" for ext, count in ordered)

    def _subdir_hint(self, root: Path, exts: tuple[str, ...]) -> str:
        """子目录里有目标文件却没扫到时，给一句能直接照做的提示。"""
        if self.recursive.isChecked():
            return ""
        evidence = pipeline.subdir_evidence(root, exts)
        if not evidence:
            return ""
        return f"提示：{evidence}，勾选「含子目录」后重新扫描。"

    def _refresh_summary(self) -> None:
        run = self._run
        if run is None:
            self.summary.setText("尚未扫描")
            return
        text = run.summary()
        if run.llm_status in {"在线", "缓存"}:
            text += f" · AI {run.llm_status}"
        self.summary.setText(text)

    def _remember_dirs(self) -> None:
        self.cfg.match_sub_dir = self.sub_edit.text().strip()
        self.cfg.match_video_dir = self.video_edit.text().strip()
        self.cfg.match_recursive = self.recursive.isChecked()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def is_busy(self) -> bool:
        return self._busy
