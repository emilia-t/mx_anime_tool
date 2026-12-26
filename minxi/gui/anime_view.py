"""动漫番剧搜索下载工作台：多站搜种子 → 选中 → 加入下载任务。

上半区是搜索结果（来源 / 标题 / 大小 / 日期 / 做种 / 下载方式），下半区是下载
任务表。两条主线：

  * **搜索**在后台线程跑，四个来源各自独立返回；一家挂了只在状态行里点名，
    其余结果照常显示。
  * **下载**走设置里选的下载方式：默认内置下载器（``core.bt``，后台线程下载，
    界面每 400ms 轮询一次进度，可暂停 / 继续 / 取消）；选了比特彗星则把种子
    文件或磁力链接交给 BitComet，任务表里记一条「已交给比特彗星」。

按钮都会把等价的命令行回显到下方终端，和 CLI 用的是同一套内核。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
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
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import bt, btclient, btmanager, btsearch, torrent as torrent_mod
from ..core import config as config_mod
from . import theme
from .console import ConsoleWidget
from .notify import TrayNotifier
from .task import Task
from .widgets import set_variant

SEARCH_LIMIT = 20  # 每个来源最多取几条
SEARCH_FLUSH_MS = 2000  # 搜索过程中每隔 2 秒把新搜到的结果追加进列表
POLL_MS = 400  # 任务表轮询间隔

RESULT_COLUMNS = ("来源", "标题", "大小", "日期", "做种", "下载")
RESULT_WIDTHS: tuple[int | None, ...] = (86, None, 82, 88, 52, 64)

TASK_COLUMNS = ("标题", "状态", "进度", "速度", "节点", "保存位置")
TASK_WIDTHS: tuple[int | None, ...] = (None, 104, 190, 86, 48, 170)

def state_color(state: str) -> QColor:
    """下载任务状态 → 当前主题的语义色。"""
    keys = {
        bt.ST_QUEUED: "idle",
        bt.ST_VERIFYING: "run",
        bt.ST_CONNECTING: "run",
        bt.ST_DOWNLOADING: "run",
        bt.ST_PAUSED: "warn",
        bt.ST_CANCELLED: "idle",
        bt.ST_COMPLETED: "ok",
        bt.ST_FAILED: "bad",
        bt.ST_EXTERNAL: "ext",
        bt.ST_RETRYING: "warn",
    }
    return theme.qc(keys.get(state, "idle"))


def _muted(text: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setProperty("role", "hint")
    label.setWordWrap(True)
    return label


class AnimeView(QWidget):
    """「动漫番剧搜索下载」页。搜索、下载、状态判定都在 core 里，这里只管呈现。"""

    settings_requested = Signal()
    # 后台搜索线程把单个来源的结果发回界面线程（不带 QObject 跨线程直接碰控件）
    search_report = Signal(int, object)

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
        self._tasks: list[Task] = []
        self._searching = False
        self._adding = False
        self._releases: list[btsearch.Release] = []
        self._task_sig: tuple = ()
        self._task_states: dict[str, str] = {}
        self._initialized_tasks = False
        self._last_query = ""
        # 增量搜索：后台并发搜索，结果先入待显示队列，界面每 2 秒批量追加
        self._search_job: btsearch.SearchJob | None = None
        self._search_token = 0
        self._search_sources: list[str] = []
        self._search_summaries: dict[str, str] = {}
        self._search_finished_sources = 0
        self._search_total_sources = 0
        self._search_received = 0
        self._pending_releases: list[btsearch.Release] = []
        self.search_report.connect(self._on_search_report)

        self.manager = btmanager.DownloadManager(
            port=int(cfg.bt_port),
            max_peers=int(cfg.bt_max_peers),
            max_retries=int(getattr(cfg, "bt_max_retries", 2)),
            retry_delay=float(getattr(cfg, "bt_retry_delay", 5)),
        )
        self.notifier = TrayNotifier(self)

        # ============================================================ 上半区：搜索
        self.keyword = QLineEdit(self)
        self.keyword.setPlaceholderText("作品名，例如：葬送的芙莉莲 / Frieren")
        self.keyword.setClearButtonEnabled(True)
        self.keyword.returnPressed.connect(self.search)

        self.search_btn = QPushButton("搜索", self)
        self.search_btn.setDefault(True)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self.search)
        set_variant(self.search_btn, "primary")

        self.stop_btn = QPushButton("停止搜索", self)
        self.stop_btn.setToolTip("取消正在进行的搜索；已经显示出来的结果会保留，可继续下载")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_search)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        search_row.addWidget(QLabel("关键词", self))
        search_row.addWidget(self.keyword, 1)
        search_row.addWidget(self.search_btn)
        search_row.addWidget(self.stop_btn)

        # 来源勾选：记住上次的选择
        chosen = set(cfg.anime_sources or btsearch.PROVIDER_KEYS)
        self.source_boxes: dict[str, QCheckBox] = {}
        source_row = QHBoxLayout()
        source_row.setSpacing(10)
        source_row.addWidget(QLabel("来源", self))
        for spec in btsearch.PROVIDERS:
            box = QCheckBox(spec.label, self)
            box.setChecked(spec.key in chosen)
            box.setToolTip(f"{spec.note}\n{spec.home}")
            self.source_boxes[spec.key] = box
            source_row.addWidget(box)
        source_row.addStretch(1)
        hint = QLabel("中文名先试动漫花园 / 蜜柑 / ACG.RIP；Nyaa 用原名或罗马音更准", self)
        hint.setProperty("role", "hint")
        source_row.addWidget(hint)

        # 搜索结果表
        self.results = QTableWidget(0, len(RESULT_COLUMNS), self)
        self.results.setObjectName("plan")
        self.results.setFrameShape(QFrame.NoFrame)
        self.results.setShowGrid(False)
        self.results.setAlternatingRowColors(True)
        self.results.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.results.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.results.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.results.setWordWrap(False)
        self.results.setTextElideMode(Qt.ElideRight)
        self.results.verticalHeader().setVisible(False)
        self.results.verticalHeader().setDefaultSectionSize(30)
        self.results.itemSelectionChanged.connect(self._update_result_buttons)
        self.results.cellDoubleClicked.connect(lambda _r, _c: self.download_selected())
        header = self.results.horizontalHeader()
        for index, width in enumerate(RESULT_WIDTHS):
            if width is None:
                header.setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                header.setSectionResizeMode(index, QHeaderView.Interactive)
                self.results.setColumnWidth(index, width)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.results.setHorizontalHeaderLabels(list(RESULT_COLUMNS))

        self.result_status = _muted("输入关键词后点「搜索」。双击结果或点「下载选中」加入下载。", self)

        self.download_btn = QPushButton("下载选中", self)
        self.download_btn.setToolTip("把选中的资源加入下载任务（可按住 Ctrl / Shift 多选）")
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self.download_selected)

        self.page_btn = QPushButton("打开网页", self)
        self.page_btn.setToolTip("在浏览器里打开选中资源的发布页")
        self.page_btn.setEnabled(False)
        self.page_btn.clicked.connect(self.open_page)

        result_actions = QHBoxLayout()
        result_actions.setSpacing(8)
        result_actions.addWidget(self.result_status, 1)
        result_actions.addWidget(self.page_btn)
        result_actions.addWidget(self.download_btn)

        top = QWidget(self)
        top_layout = QVBoxLayout(top)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(8)
        top_layout.addLayout(search_row)
        top_layout.addLayout(source_row)
        top_layout.addWidget(self.results, 1)
        top_layout.addLayout(result_actions)

        # ============================================================ 下半区：下载任务
        self.save_edit = QLineEdit(self)
        self.save_edit.setText(cfg.anime_save_dir)
        self.save_edit.setCursorPosition(0)
        self.save_edit.setClearButtonEnabled(True)
        self.save_edit.setToolTip("留空则保存到默认目录")
        self.save_edit.textChanged.connect(self._update_save_placeholder)

        browse_btn = QPushButton("浏览…", self)
        browse_btn.clicked.connect(self._browse_save_dir)
        open_save_btn = QPushButton("打开目录", self)
        open_save_btn.setToolTip("打开当前保存目录")
        open_save_btn.clicked.connect(self._open_save_dir)

        self.engine_label = QLabel("", self)
        self.engine_label.setProperty("role", "hint")
        self.settings_btn = QPushButton("下载设置", self)
        self.settings_btn.setToolTip("去设置页选择下载方式（内置下载器 / 比特彗星）与程序目录")
        self.settings_btn.clicked.connect(self.settings_requested.emit)

        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        save_row.addWidget(QLabel("保存到", self))
        save_row.addWidget(self.save_edit, 1)
        save_row.addWidget(browse_btn)
        save_row.addWidget(open_save_btn)
        save_row.addSpacing(10)
        save_row.addWidget(self.engine_label)
        save_row.addWidget(self.settings_btn)

        self.tasks = QTableWidget(0, len(TASK_COLUMNS), self)
        self.tasks.setObjectName("plan")
        self.tasks.setFrameShape(QFrame.NoFrame)
        self.tasks.setShowGrid(False)
        self.tasks.setAlternatingRowColors(True)
        self.tasks.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tasks.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tasks.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tasks.setWordWrap(False)
        self.tasks.setTextElideMode(Qt.ElideMiddle)
        self.tasks.verticalHeader().setVisible(False)
        self.tasks.verticalHeader().setDefaultSectionSize(30)
        self.tasks.itemSelectionChanged.connect(self._update_task_buttons)
        task_header = self.tasks.horizontalHeader()
        for index, width in enumerate(TASK_WIDTHS):
            if width is None:
                task_header.setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                task_header.setSectionResizeMode(index, QHeaderView.Interactive)
                self.tasks.setColumnWidth(index, width)
        task_header.setHighlightSections(False)
        task_header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.tasks.setHorizontalHeaderLabels(list(TASK_COLUMNS))

        self.task_status = _muted("还没有下载任务。", self)

        self.pause_btn = QPushButton("暂停", self)
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._pause_selected)
        self.resume_btn = QPushButton("继续", self)
        self.resume_btn.setToolTip(
            "从已校验的分片接着下；取消 / 失败 / 暂停 / 等待重试的任务都能继续（手动继续会重置自动重试次数）"
        )
        self.resume_btn.setEnabled(False)
        self.resume_btn.clicked.connect(self._resume_selected)
        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_selected)
        self.task_open_btn = QPushButton("打开所在目录", self)
        self.task_open_btn.setEnabled(False)
        self.task_open_btn.clicked.connect(self._open_selected_dir)
        self.remove_btn = QPushButton("移除记录", self)
        self.remove_btn.setToolTip("只从任务表里移除记录，不删除已下载的文件")
        self.remove_btn.setEnabled(False)
        self.remove_btn.clicked.connect(self._remove_selected)

        task_actions = QHBoxLayout()
        task_actions.setSpacing(8)
        task_actions.addWidget(self.task_status, 1)
        for button in (self.pause_btn, self.resume_btn, self.cancel_btn):
            task_actions.addWidget(button)
        task_actions.addSpacing(8)
        task_actions.addWidget(self.task_open_btn)
        task_actions.addWidget(self.remove_btn)

        bottom = QWidget(self)
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(8)
        bottom_layout.addLayout(save_row)
        bottom_layout.addWidget(self.tasks, 1)
        bottom_layout.addLayout(task_actions)

        splitter = QSplitter(Qt.Vertical, self)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(top)
        splitter.addWidget(bottom)
        splitter.setSizes([330, 250])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(0)
        layout.addWidget(splitter, 1)

        # 任务轮询：只刷新任务表；结果表不重绘
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll_tasks)
        self._timer.start()

        # 搜索结果队列定时追加：只把新搜到的一批插到列表末尾，不重绘已有行
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(SEARCH_FLUSH_MS)
        self._flush_timer.timeout.connect(self._flush_pending_results)

        self.refresh_settings()
        self._update_save_placeholder()
        self._refresh_tasks(log_changes=False)

    # ------------------------------------------------------------------ 设置同步

    def refresh_settings(self) -> None:
        """进入页面时调用：下载方式、保存目录占位、端口配置都可能刚在设置页改过。"""
        self.manager.configure(
            port=int(self.cfg.bt_port),
            max_peers=int(self.cfg.bt_max_peers),
            max_retries=int(getattr(self.cfg, "bt_max_retries", 2)),
            retry_delay=float(getattr(self.cfg, "bt_retry_delay", 5)),
        )
        self.notifier.attach(self.window())
        engine = btclient.normalize_engine(self.cfg.anime_engine)
        if engine == btclient.ENGINE_BITCOMET:
            probe = btclient.probe_bitcomet(self.cfg.bitcomet_dir)
            text = "下载方式：比特彗星"
            if probe.ok:
                text += f"（{Path(probe.exe).name}）"
                self.engine_label.setStyleSheet(f"color: {theme.MUTED_INK};")
            else:
                text += "（未找到程序）"
                self.engine_label.setStyleSheet(f"color: {theme.AMBER};")
            self.engine_label.setToolTip(probe.message)
            self.engine_label.setText(text)
        else:
            self.engine_label.setText("下载方式：内置下载器")
            self.engine_label.setToolTip("由 mx_anime_tool 自己下载，进度 / 暂停 / 续传都在下面的任务表里")
            self.engine_label.setStyleSheet(f"color: {theme.MUTED_INK};")
        if not self.save_edit.hasFocus():
            # 用户没在编辑时跟随设置页里的保存目录
            current = self.save_edit.text().strip()
            if not current or current == getattr(self, "_last_cfg_save_dir", ""):
                self.save_edit.setText(self.cfg.anime_save_dir)
        self._last_cfg_save_dir = self.cfg.anime_save_dir

    def _update_save_placeholder(self) -> None:
        self.save_edit.setPlaceholderText(str(btclient.default_download_dir()))

    def _save_cfg(self) -> None:
        try:
            self.cfg.save()
        except OSError:
            pass

    def _browse_save_dir(self) -> None:
        start = self.save_edit.text().strip() or str(btclient.default_download_dir())
        chosen = QFileDialog.getExistingDirectory(self, "选择下载保存目录", start)
        if chosen:
            self.save_edit.setText(chosen)

    def _open_save_dir(self) -> None:
        target = btclient.resolve_save_dir(self.save_edit.text())
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.console.write(f"无法创建保存目录：{exc}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # ------------------------------------------------------------------ 任务基础设施

    def _start_task(self, fn, on_done) -> None:
        task = Task(fn)
        task.finished.connect(on_done)
        task.failed.connect(self._on_task_failed)
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _msg, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_task_failed(self, message: str) -> None:
        self._searching = False
        self._adding = False
        self.search_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._flush_timer.stop()
        self.download_btn.setEnabled(bool(self._selected_rows()))
        self.console.write(f"操作失败：{message}", "error")
        self.result_status.setText("操作失败，详情见下方终端")
        self.task_status.setText("操作失败，详情见下方终端")

    # ------------------------------------------------------------------ 搜索

    def _selected_source_keys(self) -> list[str]:
        return [key for key, box in self.source_boxes.items() if box.isChecked()]

    def search(self) -> None:
        if self._searching:
            return
        query = self.keyword.text().strip()
        if not query:
            self.console.write("先输入搜索关键词，例如作品名。", "warn")
            self.result_status.setText("还没有输入关键词")
            return
        sources = self._selected_source_keys()
        if not sources:
            self.console.write("至少勾选一个搜索来源。", "warn")
            self.result_status.setText("没有勾选来源")
            return

        self.cfg.anime_sources = [key for key, box in self.source_boxes.items() if box.isChecked()]
        self._save_cfg()
        self._last_query = query

        argv = ["anime", "search", query, "--source", ",".join(sources)]
        self.console.echo(argv)
        self._searching = True
        self.search_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.download_btn.setEnabled(False)
        self.page_btn.setEnabled(False)
        self.result_status.setText(f"正在搜索「{query}」…")
        self.results.setRowCount(0)
        self._releases = []
        self._pending_releases = []
        self._search_summaries = {}
        self._search_sources = list(sources)
        self._search_total_sources = len(sources)
        self._search_finished_sources = 0
        self._search_received = 0
        if self._search_job is not None:
            self._search_job.cancel()
        self._search_token += 1
        token = self._search_token
        job = btsearch.SearchJob(
            query,
            sources=sources,
            limit=SEARCH_LIMIT,
            on_report=lambda report, tok=token: self.search_report.emit(tok, report),
        )
        self._search_job = job
        # 每隔 2 秒把这段时间搜到的结果按到达顺序追加到列表
        self._flush_timer.start()
        job.start()

    def _update_search_progress(self) -> None:
        if not self._searching:
            return
        query = self._last_query or self.keyword.text().strip()
        self.result_status.setText(
            f"正在搜索「{query}」… 已显示 {len(self._releases)} 条，"
            f"已收到 {self._search_received} 条"
            f"（{self._search_finished_sources}/{self._search_total_sources} 个来源）"
        )

    def _on_search_report(self, token: int, report: object) -> None:
        """后台来源返回：先放进待显示队列，不立刻重绘列表。"""
        if token != self._search_token or not self._searching:
            return
        if not isinstance(report, btsearch.SearchReport):
            return
        self._search_finished_sources += 1
        if report.error:
            self._search_summaries[report.provider] = f"{report.label} 失败"
            self.console.write(f"{report.label}：{report.error}", "warn")
        else:
            self._search_summaries[report.provider] = (
                f"{report.label} {len(report.releases)} 条"
            )
            self.console.write(f"{report.label}：{len(report.releases)} 条", "ok")
            if report.releases:
                self._pending_releases.extend(report.releases)
                self._search_received += len(report.releases)
        if self._search_finished_sources >= self._search_total_sources:
            self._finish_search()
        else:
            self._update_search_progress()

    def _flush_pending_results(self) -> None:
        """每 2 秒定时把队列里新搜到的结果追加到结果表末尾。"""
        if not self._searching:
            return
        if self._pending_releases:
            batch = self._pending_releases
            self._pending_releases = []
            self._append_releases(batch)
        self._update_search_progress()

    def _append_releases(self, releases: list[btsearch.Release]) -> None:
        if not releases:
            return
        start = len(self._releases)
        self._releases.extend(releases)
        self.results.setUpdatesEnabled(False)
        try:
            self.results.setRowCount(len(self._releases))
            for offset, release in enumerate(releases):
                self._add_result_row(start + offset, release)
        finally:
            self.results.setUpdatesEnabled(True)
        self._update_result_buttons()

    def _finish_search(self) -> None:
        if not self._searching:
            return
        # 收尾：最后一批刚到但还没到 2 秒定时点的结果也补进列表
        if self._pending_releases:
            batch = self._pending_releases
            self._pending_releases = []
            self._append_releases(batch)
        self._flush_timer.stop()
        self._searching = False
        self._search_job = None
        self.search_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        parts = [
            self._search_summaries.get(key, f"{btsearch.provider_label(key)} —")
            for key in self._search_sources
        ]
        summary = " · ".join(parts)
        count = len(self._releases)
        if count:
            self.result_status.setText(
                f"共 {count} 条（{summary}）。选中后点「下载选中」或双击。"
            )
            self.console.write(f"共找到 {count} 条资源：{summary}", "ok")
        else:
            self.result_status.setText(f"没有结果（{summary}）。换个关键词试试。")
            self.console.write(f"没有搜到结果：{summary}", "warn")
        self._update_result_buttons()

    def stop_search(self) -> None:
        """停止搜索：作废本次搜索的后续回调，保留已经显示出来的结果。"""
        if not self._searching:
            return
        self._search_token += 1
        job = self._search_job
        self._search_job = None
        if job is not None:
            job.cancel()
        self._flush_timer.stop()
        self._pending_releases = []
        self._searching = False
        self.search_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.result_status.setText(f"已停止搜索（已显示 {len(self._releases)} 条）。")
        self.console.write("已停止搜索。", "warn")
        self._update_result_buttons()

    def _fill_results(self, releases: list[btsearch.Release]) -> None:
        self.results.setUpdatesEnabled(False)
        try:
            self.results.setRowCount(0)
            self.results.setRowCount(len(releases))
            for row, release in enumerate(releases):
                self._add_result_row(row, release)
        finally:
            self.results.setUpdatesEnabled(True)

    def _add_result_row(self, row: int, release: btsearch.Release) -> None:
        source = QTableWidgetItem(release.provider_name)
        source.setData(Qt.UserRole, row)

        title = QTableWidgetItem(release.title)
        tips = [release.title]
        if release.detail_text:
            tips.append(release.detail_text)
        if release.page:
            tips.append(release.page)
        if release.source_text == "仅磁力":
            tips.append("这条只有磁力链接：内置下载器需要 .torrent 种子，请改用比特彗星或换一条带种子的结果")
        title.setToolTip("\n".join(tips))

        size = QTableWidgetItem(release.size_text)
        date = QTableWidgetItem(release.date or "—")
        seeders = QTableWidgetItem(str(release.seeders) if release.seeders >= 0 else "—")
        seeders.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if release.seeders > 0:
            seeders.setForeground(theme.qc("ok"))

        mode = QTableWidgetItem(release.source_text)
        if release.source_text == "仅磁力":
            mode.setForeground(theme.qc("warn"))
            mode.setToolTip("只有磁力链接，内置下载器不能直接处理；选比特彗星可用")
        elif release.source_text == "种子":
            mode.setForeground(theme.qc("ok"))

        for column, cell in enumerate((source, title, size, date, seeders, mode)):
            self.results.setItem(row, column, cell)

    def _selected_rows(self) -> list[int]:
        rows = sorted({index.row() for index in self.results.selectionModel().selectedRows()})
        return [row for row in rows if 0 <= row < len(self._releases)]

    def _update_result_buttons(self) -> None:
        has_selection = bool(self._selected_rows())
        self.download_btn.setEnabled(has_selection and not self._searching and not self._adding)
        page_row = self.results.currentRow()
        has_page = 0 <= page_row < len(self._releases) and bool(self._releases[page_row].page)
        self.page_btn.setEnabled(has_page and not self._searching)

    def _current_release(self) -> btsearch.Release | None:
        row = self.results.currentRow()
        if 0 <= row < len(self._releases):
            return self._releases[row]
        return None

    def open_page(self) -> None:
        release = self._current_release()
        if release is None or not release.page:
            self.console.write("选中一条带发布页的结果，再打开网页。", "warn")
            return
        QDesktopServices.openUrl(QUrl(release.page))

    # ------------------------------------------------------------------ 下载

    def download_selected(self) -> None:
        if self._adding or self._searching:
            return
        rows = self._selected_rows()
        if not rows:
            self.console.write("先在搜索结果里选中要下载的条目。", "warn")
            return
        releases = [self._releases[row] for row in rows]
        save_raw = self.save_edit.text().strip()
        save_dir = btclient.resolve_save_dir(save_raw)
        engine = btclient.normalize_engine(self.cfg.anime_engine)

        if engine == btclient.ENGINE_BITCOMET:
            probe = btclient.probe_bitcomet(self.cfg.bitcomet_dir)
            if not probe.ok:
                self.console.write(f"比特彗星不可用：{probe.message}", "error")
                QMessageBox.warning(
                    self,
                    "比特彗星不可用",
                    f"{probe.message}\n\n请到设置页填写 BitComet 程序目录，或把下载方式改成内置下载器。",
                )
                self.settings_requested.emit()
                return

        # 记住保存目录供下次使用
        self.cfg.anime_save_dir = save_raw
        self._save_cfg()

        query = self._last_query or self.keyword.text().strip()
        for row, release in zip(rows, releases):
            self.console.echo(
                [
                    "anime",
                    "get",
                    query,
                    "--index",
                    str(row + 1),
                    "--source",
                    release.provider,
                    "--save",
                    str(save_dir),
                    "--engine",
                    engine,
                    "--yes",
                ]
            )
        self._adding = True
        self.download_btn.setEnabled(False)
        self.result_status.setText(f"正在获取种子并添加 {len(releases)} 个任务…")

        def work() -> list[tuple[bool, str]]:
            self.manager.configure(
                port=int(self.cfg.bt_port),
                max_peers=int(self.cfg.bt_max_peers),
                max_retries=int(getattr(self.cfg, "bt_max_retries", 2)),
                retry_delay=float(getattr(self.cfg, "bt_retry_delay", 5)),
            )
            results: list[tuple[bool, str]] = []
            for release in releases:
                results.append(self._add_one(release, save_dir, engine))
            return results

        self._start_task(work, self._on_added)

    def _add_one(
        self, release: btsearch.Release, save_dir: Path, engine: str
    ) -> tuple[bool, str]:
        """在后台线程里添加单个任务。不碰任何控件。"""
        title = release.title
        try:
            if engine == btclient.ENGINE_BITCOMET:
                target, resolved = btclient.prepare_target(release, config_mod.app_dir())
                record = self.manager.add_external(
                    target,
                    bitcomet_dir=self.cfg.bitcomet_dir,
                    title=resolved.title,
                    source=resolved.provider_name,
                    page=resolved.page,
                    save_dir=save_dir,
                )
                return True, f"已交给比特彗星：{record.title}"
            resolved, data = btsearch.fetch_torrent(release)
            record = self.manager.add_builtin(
                data,
                title=resolved.title,
                source=resolved.provider_name,
                page=resolved.page,
                save_dir=save_dir,
                magnet=resolved.magnet,
            )
            return True, f"已加入下载：{record.title} → {record.output_dir}"
        except btsearch.SearchError as exc:
            return False, f"{title}：{exc}"
        except torrent_mod.TorrentError as exc:
            return False, f"{title}：种子解析失败：{exc}"
        except btclient.ClientError as exc:
            return False, f"{title}：{exc}"
        except (bt.BtError, OSError) as exc:
            return False, f"{title}：{exc}"
        except Exception as exc:  # noqa: BLE001 - 单个任务失败不能拖垮同批其它任务
            return False, f"{title}：{type(exc).__name__}: {exc}"

    def _on_added(self, results: list[tuple[bool, str]]) -> None:
        self._adding = False
        ok_count = sum(1 for ok, _msg in results if ok)
        fail_count = len(results) - ok_count
        for ok, message in results:
            self.console.write(message, "ok" if ok else "error")
        if fail_count:
            self.result_status.setText(f"已添加 {ok_count} 个任务，失败 {fail_count} 个（原因见终端）。")
        else:
            self.result_status.setText(f"已添加 {ok_count} 个任务，进度见下方下载任务表。")
        self._update_result_buttons()
        self._refresh_tasks()

    # ------------------------------------------------------------------ 任务表

    def _task_signature(self, records: list[btmanager.TaskRecord]) -> tuple:
        return tuple(
            (item.id, item.state, item.downloaded, int(item.speed), item.peers, item.message, item.error)
            for item in records
        )

    def _selected_task_id(self) -> str:
        row = self.tasks.currentRow()
        if row < 0:
            return ""
        cell = self.tasks.item(row, 0)
        return str(cell.data(Qt.UserRole) or "") if cell is not None else ""

    def _poll_tasks(self) -> None:
        if self.manager.active_count() > 0:
            self._refresh_tasks()
        elif self._adding:
            return
        else:
            # 没有活跃任务时只在需要时轻量检查（例如外部添加了任务）
            records = self.manager.list_tasks()
            if self._task_signature(records) != self._task_sig:
                self._refresh_tasks()

    def _refresh_tasks(self, log_changes: bool = True) -> None:
        records = self.manager.refresh() if self.manager.active_count() > 0 else self.manager.list_tasks()
        sig = self._task_signature(records)
        if sig == self._task_sig:
            self._update_task_buttons()
            return
        self._task_sig = sig

        # 状态变化写终端（首次填充不刷屏）；最终失败还要发提醒
        if log_changes and self._initialized_tasks:
            for record in records:
                previous = self._task_states.get(record.id)
                self._task_states[record.id] = record.state
                if previous is None or previous == record.state:
                    continue
                if record.state == bt.ST_COMPLETED:
                    self.console.write(
                        f"下载完成：{record.title} → {record.output_dir}", "ok"
                    )
                elif record.state == bt.ST_FAILED:
                    detail = record.error or record.message or "未知错误"
                    suffix = f"（已自动重试 {record.retries} 次）" if record.retries else ""
                    self.console.write(f"下载失败：{record.title}：{detail}{suffix}", "error")
                    if previous != bt.ST_FAILED:
                        self._notify_failure(record)
                elif record.state == bt.ST_RETRYING:
                    self.console.write(
                        f"下载失败，将自动重试：{record.title} — {record.message}", "warn"
                    )
                elif previous == bt.ST_RETRYING and record.state in bt.ACTIVE_STATES:
                    self.console.write(
                        f"开始第 {record.retries} 次自动重试：{record.title}", "info"
                    )
                elif record.state == bt.ST_PAUSED:
                    self.console.write(f"已暂停：{record.title}", "info")
                elif record.state == bt.ST_CANCELLED:
                    self.console.write(f"已取消：{record.title}", "warn")
        else:
            for record in records:
                self._task_states.setdefault(record.id, record.state)
        self._initialized_tasks = True

        selected = self._selected_task_id()
        scroll = self.tasks.verticalScrollBar().value()
        self.tasks.setUpdatesEnabled(False)
        try:
            self.tasks.setRowCount(0)
            self.tasks.setRowCount(len(records))
            restore_row = -1
            for row, record in enumerate(records):
                self._add_task_row(row, record)
                if record.id == selected:
                    restore_row = row
            if restore_row >= 0:
                self.tasks.selectRow(restore_row)
        finally:
            self.tasks.setUpdatesEnabled(True)
        self.tasks.verticalScrollBar().setValue(scroll)

        active = sum(1 for item in records if item.state in bt.ACTIVE_STATES)
        waiting = sum(1 for item in records if item.state == bt.ST_RETRYING)
        failed = sum(1 for item in records if item.state == bt.ST_FAILED)
        if not records:
            self._set_task_status("还没有下载任务。搜索后选中资源点「下载选中」即可。", None)
        elif active or waiting:
            total_speed = sum(item.speed for item in records if item.state == bt.ST_DOWNLOADING)
            parts = [f"共 {len(records)} 个任务"]
            if active:
                parts.append(f"{active} 个进行中")
                parts.append(f"总速度 {bt.format_speed(total_speed)}")
            if waiting:
                parts.append(f"{waiting} 个等待自动重试")
            if failed:
                parts.append(f"失败 {failed} 个（选中后点「继续」可手动重试）")
            self._set_task_status(
                " · ".join(parts), theme.qc("bad") if failed else theme.qc("warn")
            )
        else:
            done = sum(1 for item in records if item.state == bt.ST_COMPLETED)
            text = f"共 {len(records)} 个任务 · 已完成 {done} 个"
            if failed:
                text += f" · 失败 {failed} 个（选中后点「继续」可手动重试）"
            self._set_task_status(text, theme.qc("bad") if failed else None)
        self._update_task_buttons()

    def _set_task_status(self, text: str, color: QColor | None) -> None:
        self.task_status.setText(text)
        self.task_status.setStyleSheet(
            f"color: {color.name()};"
            if color is not None
            else f"color: {theme.MUTED_INK};"
        )

    def _notify_failure(self, record: btmanager.TaskRecord) -> None:
        """最终失败时的提醒：任务表状态栏标红 + 系统托盘通知 + 任务栏闪烁。"""
        detail = record.error or record.message or "未知错误"
        if record.retries:
            detail += f"（已自动重试 {record.retries} 次）"
        if not bool(getattr(self.cfg, "bt_notify", True)):
            return
        self.notifier.attach(self.window())
        self.notifier.notify(
            "mx_anime_tool · 下载失败",
            f"{record.title}\n{detail}",
        )

    def _add_task_row(self, row: int, record: btmanager.TaskRecord) -> None:
        title = QTableWidgetItem(record.title)
        title.setData(Qt.UserRole, record.id)
        title.setToolTip(f"{record.title}\n{record.name or ''}\n{record.page or ''}".strip())

        state = QTableWidgetItem(record.state_label)
        state.setForeground(state_color(record.state))
        state.setToolTip(record.message or record.error or record.state_label)

        progress = QTableWidgetItem(record.progress_text)
        if record.state == bt.ST_DOWNLOADING and record.total > 0:
            progress.setToolTip(
                f"{bt.format_size(record.downloaded)} / {bt.format_size(record.total)}"
                f" · 剩余 {bt.format_eta(max(0, record.total - record.downloaded) / record.speed if record.speed > 0 else None)}"
            )
        elif record.message:
            progress.setToolTip(record.message)

        speed = QTableWidgetItem(
            bt.format_speed(record.speed) if record.state == bt.ST_DOWNLOADING else "—"
        )
        speed.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        peers = QTableWidgetItem(
            str(record.peers) if record.engine == btclient.ENGINE_BUILTIN and record.state in bt.ACTIVE_STATES else "—"
        )
        peers.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        location = QTableWidgetItem(record.output_dir or record.save_dir)
        location.setToolTip(record.output_dir or record.save_dir)

        for column, cell in enumerate((title, state, progress, speed, peers, location)):
            self.tasks.setItem(row, column, cell)

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：重铺引擎说明、结果表与任务表的颜色。"""
        self.refresh_settings()
        if self._releases:
            self._fill_results(self._releases)
        self._task_sig = None
        self._refresh_tasks(log_changes=False)

    def _selected_record(self) -> btmanager.TaskRecord | None:
        task_id = self._selected_task_id()
        if not task_id:
            return None
        return self.manager.get(task_id)

    def _update_task_buttons(self) -> None:
        record = self._selected_record()
        stoppable = record is not None and (
            record.state in bt.ACTIVE_STATES or record.state == bt.ST_RETRYING
        )
        self.pause_btn.setEnabled(stoppable)
        self.resume_btn.setEnabled(
            record is not None
            and record.engine == btclient.ENGINE_BUILTIN
            and record.state in bt.RESUMABLE_STATES
        )
        self.cancel_btn.setEnabled(stoppable)
        self.remove_btn.setEnabled(record is not None)
        self.task_open_btn.setEnabled(record is not None)

    def _pause_selected(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        if self.manager.pause(record.id):
            self.console.write(f"暂停：{record.title}（已校验的分片会保留）", "info")
        self._refresh_tasks()

    def _resume_selected(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        if self.manager.resume(record.id):
            self.console.write(f"继续下载：{record.title}", "info")
        else:
            self.console.write(
                f"无法继续「{record.title}」：种子缓存不存在或当前状态不允许。", "warn"
            )
        self._refresh_tasks()

    def _cancel_selected(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        if self.manager.cancel(record.id):
            self.console.write(f"取消：{record.title}（已下载的部分保留，可再点继续）", "warn")
        self._refresh_tasks()

    def _open_selected_dir(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        folder = None
        for candidate in (record.output_dir, record.save_dir):
            if candidate and Path(candidate).exists():
                folder = Path(candidate)
                break
        if folder is None:
            self.console.write(f"目录还不存在：{record.output_dir or record.save_dir}", "warn")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _remove_selected(self) -> None:
        record = self._selected_record()
        if record is None:
            return
        if record.state in bt.ACTIVE_STATES:
            answer = QMessageBox.question(
                self,
                "移除任务",
                f"「{record.title}」还在下载中。\n\n移除会停止下载并删掉任务记录"
                "（已下载的部分保留在磁盘上，不会删除文件）。\n\n继续移除吗？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        if self.manager.remove(record.id):
            self._task_states.pop(record.id, None)
            self.console.write(f"已移除任务记录：{record.title}", "info")
        self._refresh_tasks()

    def shutdown(self) -> None:
        """主窗口关闭时调用：暂停后台下载并保存任务表，取消还在跑的搜索。"""
        self._timer.stop()
        self._flush_timer.stop()
        self._search_token += 1
        job = self._search_job
        self._search_job = None
        if job is not None:
            job.cancel()
        self.manager.shutdown()
        self.notifier.close()
