"""动漫管理页：只读扫描 → 构建索引（本地 / AI）→ 搜索 / 查看资源 / 补全元数据。

卡片的「动漫仓库」是独立工具页（见 ``library_cards.py`` 的 ``WarehouseView``），本页只负责
扫描、构建、搜索、明细与元数据维护。

根目录与索引文件位置只在设置页配置；本页只读展示当前配置，不提供修改入口。
构建产物是独立的索引 JSON，界面所有信息都来自它，后续可视化直接读同一份数据。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import library as library_mod
from ..core import llm
from ..core import watch as watch_mod
from . import theme
from .console import ConsoleWidget
from .task import Task
from .widgets import NoWheelComboBox, page_header, set_variant

WORK_COLUMNS = ("作品", "类别", "元数据 / 原名", "资源", "体积", "字幕", "上次播放")
WORK_WIDTHS = (None, 60, 165, 195, 72, 84, 100)  # None = 拉伸
DETAIL_COLUMNS = ("类型", "名称 / 相对路径", "大小", "说明", "播放进度")
DETAIL_WIDTHS = (96, None, 72, 230, 92)


def _human(size: float) -> str:
    return library_mod.human_size(size)


def _meta_column(work: dict) -> str:
    meta = work.get("metadata") or {}
    if isinstance(meta, dict) and (meta.get("name_cn") or meta.get("name")):
        text = str(meta.get("name_cn") or meta.get("name"))
        if meta.get("manual"):
            text += "（手动）"
        return text
    ai = work.get("ai") or {}
    if isinstance(ai, dict):
        for key in ("title_zh", "title_ja", "title_romaji", "title_en"):
            value = str(ai.get(key) or "").strip()
            if value:
                return f"[AI] {value}"
    return "—"


def _resources_text(stats: dict) -> str:
    bits: list[str] = []
    if stats.get("episode_count"):
        bits.append(f"正片 {stats['episode_count']}")
    if stats.get("movie_count"):
        bits.append(f"剧场版 {stats['movie_count']}")
    extra = int(stats.get("extra_video_count", 0)) - int(stats.get("unknown_count", 0))
    if extra > 0:
        bits.append(f"特典/衍生 {extra}")
    if stats.get("unknown_count"):
        bits.append(f"未知 {stats['unknown_count']}")
    if stats.get("cd_album_count"):
        bits.append(f"CD {stats['cd_album_count']}")
    return " · ".join(bits) if bits else "无视频资源"


def _video_desc(resource: dict) -> str:
    bits: list[str] = []
    if resource.get("resolution"):
        bits.append(str(resource["resolution"]))
    embedded = resource.get("embedded_subtitles") or []
    if embedded:
        langs: list[str] = []
        for track in embedded:
            label = str(track.get("lang") or "未标注")
            if label not in langs:
                langs.append(label)
        bits.append(f"内嵌字幕 {len(embedded)} 轨（{'/'.join(langs)}）")
    external = resource.get("external_subtitles") or []
    if external:
        combos: list[str] = []
        for sub in external:
            combo = "".join(sub.get("labels") or []) or "未标注"
            if combo not in combos:
                combos.append(combo)
        bits.append(f"外挂字幕 {len(external)} 个（{' / '.join(combos)}）")
    sidecars = resource.get("audio_sidecars") or []
    if sidecars:
        labels: list[str] = []
        for side in sidecars:
            label = str(side.get("channels") or "独立音轨")
            if label not in labels:
                labels.append(label)
        bits.append("配套音轨 " + "、".join(labels))
    if resource.get("container_error"):
        bits.append("容器读取失败：" + str(resource["container_error"]))
    elif resource.get("container_note"):
        bits.append(str(resource["container_note"]))
    return " · ".join(bits) if bits else "—"


class MetadataDialog(QDialog):
    """手动重新匹配 / 解除某部作品的 Bangumi 元数据。"""

    def __init__(
        self,
        work: dict,
        library_obj: dict,
        index_file: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("匹配元数据")
        self.resize(600, 460)
        self.work = work
        self.library_obj = library_obj
        self.index_file = index_file
        self.changed = False
        self.result_message = ""
        self._tasks: list[Task] = []
        self._loading = False

        title = QLabel(f"{work.get('title', '')}（{work.get('category_label', '')}）", self)
        title.setStyleSheet("font-weight: 600;")
        current = work.get("metadata") or {}
        if isinstance(current, dict) and current.get("id"):
            current_text = (
                f"当前元数据：{current.get('name_cn') or current.get('name')}"
                f"（#{current.get('id')}）"
                + (" · 手动绑定" if current.get("manual") else "")
            )
        else:
            current_text = "当前元数据：未匹配"
        self.current_label = QLabel(current_text, self)
        self.current_label.setProperty("role", "hint")
        self.current_label.setWordWrap(True)

        self.query_edit = QLineEdit(self)
        self.query_edit.setPlaceholderText("输入作品名搜索 Bangumi 条目")
        self.query_edit.setText(self._default_query())
        self.query_edit.returnPressed.connect(self.do_search)
        self.search_btn = QPushButton("搜索", self)
        self.search_btn.clicked.connect(self.do_search)
        set_variant(self.search_btn, "primary")
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        search_row.addWidget(self.query_edit, 1)
        search_row.addWidget(self.search_btn)

        self.results = QListWidget(self)
        self.results.setAlternatingRowColors(True)
        self.results.currentItemChanged.connect(self._on_selection_changed)
        self.results.itemDoubleClicked.connect(lambda _item: self.do_bind())

        self.status = QLabel("", self)
        self.status.setWordWrap(True)
        self.status.setProperty("role", "hint")

        self.bind_btn = QPushButton("绑定选中条目", self)
        self.bind_btn.setEnabled(False)
        set_variant(self.bind_btn, "primary")
        self.bind_btn.clicked.connect(self.do_bind)

        self.unbind_btn = QPushButton("解除绑定", self)
        self.unbind_btn.setEnabled(bool(isinstance(current, dict) and current.get("id")))
        self.unbind_btn.clicked.connect(self.do_unbind)

        close_btn = QPushButton("关闭", self)
        close_btn.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.bind_btn)
        buttons.addWidget(self.unbind_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(self.current_label)
        layout.addLayout(search_row)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.status)
        layout.addLayout(buttons)

        QTimer.singleShot(0, self.do_search)

    def _default_query(self) -> str:
        meta = self.work.get("metadata") or {}
        if isinstance(meta, dict):
            for key in ("name_cn", "name"):
                if meta.get(key):
                    return str(meta[key])
        ai = self.work.get("ai") or {}
        if isinstance(ai, dict):
            for key in ("title_ja", "title_romaji", "title_zh", "title_en"):
                if ai.get(key):
                    return str(ai[key])
        return str(self.work.get("title") or "")

    def _set_color(self, level: str) -> None:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        self.status.setStyleSheet(f"color: {colors.get(level, theme.MUTED_INK)};")

    def _set_status(self, text: str, level: str = "") -> None:
        self._set_color(level)
        self.status.setText(text)

    def _set_loading(self, loading: bool) -> None:
        self._loading = loading
        self.search_btn.setEnabled(not loading)
        self.query_edit.setEnabled(not loading)
        self.bind_btn.setEnabled(
            not loading and self.results.currentItem() is not None
        )
        self.unbind_btn.setEnabled(
            not loading
            and bool((self.work.get("metadata") or {}).get("id"))
        )

    def _start(self, fn, on_done, failure_prefix: str) -> None:
        task = Task(fn)
        task.finished.connect(on_done)
        task.failed.connect(
            lambda message, prefix=failure_prefix: self._on_task_failed(prefix, message)
        )
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _message, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_task_failed(self, prefix: str, message: str) -> None:
        self._set_loading(False)
        self._set_status(f"{prefix}：{message}", "error")

    def do_search(self) -> None:
        if self._loading:
            return
        keyword = self.query_edit.text().strip()
        if not keyword:
            self._set_status("请输入关键词。", "warn")
            return
        self._set_loading(True)
        self.results.clear()
        self._set_status("正在搜索 Bangumi…", "")
        self._start(
            lambda: library_mod.search_subjects(keyword, limit=8),
            self._on_results,
            "搜索失败",
        )

    def _on_results(self, items: list) -> None:
        self._set_loading(False)
        self.results.clear()
        for item in items or []:
            name_cn = str(item.get("name_cn") or "")
            name = str(item.get("name") or "")
            label = name_cn or name or f"#{item.get('id')}"
            if name and name_cn and name != name_cn:
                label += f"  /  {name}"
            if item.get("date"):
                label += f"  ·  {item['date']}"
            label += f"  ·  #{item.get('id')}"
            row = QListWidgetItem(label)
            row.setData(Qt.ItemDataRole.UserRole, item)
            summary = str(item.get("summary") or "").strip()
            row.setToolTip(summary[:800] if summary else label)
            self.results.addItem(row)
        if not items:
            self._set_status("没有找到条目，换个关键词试试。", "warn")
            return
        self.results.setCurrentRow(0)
        self._set_status(f"找到 {len(items)} 条，选中后点「绑定选中条目」。", "")

    def _on_selection_changed(self, *_args) -> None:
        if not self._loading:
            self.bind_btn.setEnabled(self.results.currentItem() is not None)

    def do_bind(self) -> None:
        if self._loading:
            return
        item = self.results.currentItem()
        if item is None:
            return
        subject = item.data(Qt.ItemDataRole.UserRole) or {}
        try:
            subject_id = int(subject.get("id"))
        except (TypeError, ValueError):
            self._set_status("这条结果缺少条目编号。", "error")
            return
        self._set_loading(True)
        self._set_status("正在绑定并缓存封面…", "")
        self._start(
            lambda: library_mod.bind_metadata(
                self.library_obj,
                self.work["id"],
                subject_id,
                index_file=self.index_file,
                timeout=20,
            ),
            self._on_bound,
            "绑定失败",
        )

    def _on_bound(self, metadata: dict) -> None:
        self._set_loading(False)
        self.changed = True
        name = metadata.get("name_cn") or metadata.get("name") or ""
        self.result_message = f"已绑定元数据：{name}（#{metadata.get('id')}）"
        self.accept()

    def do_unbind(self) -> None:
        if self._loading:
            return
        if library_mod.unbind_metadata(self.library_obj, self.work["id"]):
            self.changed = True
            self.result_message = "已解除元数据绑定"
            self.accept()


class LibraryView(QWidget):
    settings_requested = Signal()

    def __init__(
        self,
        console: ConsoleWidget,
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
        self._tasks: list[Task] = []
        self._busy = False
        self._filling = False
        self._library: dict | None = None
        self._work_by_id: dict[str, dict] = {}
        self._selected_id: str | None = None
        self._scan: dict | None = None
        self._scan_sig: tuple[str, str] | None = None
        self._tv_root = ""
        self._movie_root = ""
        self._index_path = library_mod.resolve_index_path(cfg.library_index_path)
        self._status_level = ""

        # --- 根目录提示（只读，去设置页修改） ---
        self.root_label = QLabel("", self)
        self.root_label.setProperty("role", "hint")
        self.root_label.setWordWrap(True)
        self.root_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.settings_btn = QPushButton("去设置…", self)
        self.settings_btn.setToolTip("番剧 / 剧场版根目录与索引文件位置在设置页配置")
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        root_row = QHBoxLayout()
        root_row.setSpacing(8)
        root_row.addWidget(self.root_label, 1)
        root_row.addWidget(self.settings_btn, 0, Qt.AlignmentFlag.AlignTop)

        # --- 搜索行 ---
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("搜索作品名 / 原名 / 文件名 / 字幕组…（空格分隔多个词）")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._refresh_works_tree)
        self.category_combo = NoWheelComboBox(self)
        self.category_combo.addItem("全部类别", "all")
        self.category_combo.addItem("番剧", library_mod.CATEGORY_TV)
        self.category_combo.addItem("剧场版", library_mod.CATEGORY_MOVIE)
        self.category_combo.currentIndexChanged.connect(self._refresh_works_tree)
        self.filter_label = QLabel("", self)
        self.filter_label.setProperty("role", "hint")
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.category_combo)
        search_row.addWidget(self.filter_label)

        # --- 动作行 ---
        self.scan_btn = QPushButton("扫描", self)
        self.scan_btn.setToolTip("只读清点番剧 / 剧场版根目录下的所有文件资产，不写索引")
        self.scan_btn.clicked.connect(self.scan_now)
        set_variant(self.scan_btn, "primary")

        self.build_local_btn = QPushButton("构建（本地）", self)
        self.build_local_btn.setToolTip(
            "按本地规则构建索引：解析 MKV / MP4 内嵌字幕与音轨、配对同名外挂字幕与配套音轨、归并 CD 专辑"
        )
        self.build_local_btn.clicked.connect(lambda: self.build_now("local"))

        self.build_ai_btn = QPushButton("构建（AI）", self)
        self.build_ai_btn.setToolTip(
            "先本地规则构建，再请大模型翻译作品标题、纠正拿不准的资源类型（推荐；需先配置 AI 服务）"
        )
        self.build_ai_btn.clicked.connect(lambda: self.build_now("ai"))

        self.meta_btn = QPushButton("拉取元数据", self)
        self.meta_btn.setToolTip("从 Bangumi 补全封面、中文 / 原名、年份、简介、标签等（已匹配的跳过）")
        self.meta_btn.clicked.connect(self.fetch_meta_now)

        self.meta_manage_btn = QPushButton("元数据…", self)
        self.meta_manage_btn.setToolTip("对选中的作品手动重新匹配或解除 Bangumi 元数据")
        self.meta_manage_btn.clicked.connect(self.open_metadata_dialog)

        self.open_btn = QPushButton("打开所在目录", self)
        self.open_btn.setToolTip("打开选中作品所在的文件夹（双击作品行也行）")
        self.open_btn.clicked.connect(self.open_selected_dir)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        action_row.addWidget(self.scan_btn)
        action_row.addWidget(self.build_local_btn)
        action_row.addWidget(self.build_ai_btn)
        action_row.addStretch(1)
        action_row.addWidget(self.meta_btn)
        action_row.addWidget(self.meta_manage_btn)
        action_row.addWidget(self.open_btn)

        self.status = QLabel("", self)
        self.status.setWordWrap(True)

        # --- 作品列表 ---
        self.works_tree = QTreeWidget(self)
        self.works_tree.setObjectName("plan")
        self.works_tree.setColumnCount(len(WORK_COLUMNS))
        self.works_tree.setHeaderLabels(list(WORK_COLUMNS))
        self.works_tree.setFrameShape(QFrame.NoFrame)
        self.works_tree.setAlternatingRowColors(True)
        self.works_tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.works_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.works_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.works_tree.setRootIsDecorated(False)
        self.works_tree.setIndentation(12)
        self.works_tree.setAllColumnsShowFocus(True)
        self.works_tree.setWordWrap(False)
        self.works_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.works_tree.setUniformRowHeights(True)
        self.works_tree.setSortingEnabled(False)
        self.works_tree.currentItemChanged.connect(self._on_work_selected)
        self.works_tree.itemDoubleClicked.connect(lambda _item, _col: self.open_selected_dir())
        header = self.works_tree.header()
        for index, width in enumerate(WORK_WIDTHS):
            if width is None:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                self.works_tree.setColumnWidth(index, width)
        header.setHighlightSections(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        # --- 资源明细 ---
        self.detail_title = QLabel("资源明细（选择一部作品）", self)
        self.detail_title.setWordWrap(True)
        self.detail_tree = QTreeWidget(self)
        self.detail_tree.setColumnCount(len(DETAIL_COLUMNS))
        self.detail_tree.setHeaderLabels(list(DETAIL_COLUMNS))
        self.detail_tree.setFrameShape(QFrame.NoFrame)
        self.detail_tree.setAlternatingRowColors(True)
        self.detail_tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.detail_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.detail_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.detail_tree.setRootIsDecorated(True)
        self.detail_tree.setIndentation(14)
        self.detail_tree.setAllColumnsShowFocus(True)
        self.detail_tree.setWordWrap(False)
        self.detail_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.detail_tree.setUniformRowHeights(True)
        self.detail_tree.itemDoubleClicked.connect(self._open_detail_item)
        detail_header = self.detail_tree.header()
        for index, width in enumerate(DETAIL_WIDTHS):
            if width is None:
                detail_header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
            else:
                detail_header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                self.detail_tree.setColumnWidth(index, width)
        detail_header.setHighlightSections(False)
        detail_header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        detail_box = QWidget(self)
        detail_layout = QVBoxLayout(detail_box)
        detail_layout.setContentsMargins(0, 4, 0, 0)
        detail_layout.setSpacing(4)
        detail_layout.addWidget(self.detail_title)
        detail_layout.addWidget(self.detail_tree, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.works_tree)
        self.splitter.addWidget(detail_box)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)

        self.summary = QLabel("", self)
        self.summary.setProperty("role", "hint")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addWidget(
            page_header(
                "动漫管理",
                "扫描番剧 / 剧场版根目录并构建独立索引，搜索作品、查看资源与配套设施、补全 Bangumi 元数据。",
            )
        )
        layout.addLayout(root_row)
        layout.addLayout(search_row)
        layout.addLayout(action_row)
        layout.addWidget(self.status)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.summary)

        self.refresh_settings()

    # ------------------------------------------------------------------ 状态 / 配置

    def _set_status(self, text: str, level: str = "") -> None:
        self._status_level = level
        self._apply_status()
        self.status.setText(text)

    def _apply_status(self) -> None:
        colors = {
            "ok": theme.OK_INK,
            "warn": theme.AMBER,
            "error": theme.ERROR_INK,
            "": theme.MUTED_INK,
        }
        self.status.setStyleSheet(
            f"color: {colors.get(self._status_level, theme.MUTED_INK)};"
        )

    def refresh_theme(self) -> None:
        self._apply_status()

    def refresh_settings(self) -> None:
        """进入页面时重新读取设置页的根目录 / 索引路径，并尽可能重新加载索引。"""
        tv = (self.cfg.library_tv_root or "").strip()
        movie = (self.cfg.library_movie_root or "").strip()
        if (tv, movie) != (self._tv_root, self._movie_root):
            self._scan = None
            self._scan_sig = None
        self._tv_root, self._movie_root = tv, movie
        self._index_path = library_mod.resolve_index_path(self.cfg.library_index_path)
        self._update_root_label()
        if self._busy:
            return
        library = library_mod.load_index(self.cfg.library_index_path)
        self._install_library(library)
        if library is None:
            if not tv and not movie:
                self._set_status(
                    "还没有配置番剧 / 剧场版根目录：请点右上角「去设置…」填写后再扫描构建。",
                    "warn",
                )
            else:
                self._set_status("尚未构建索引：先点「扫描」清点文件资产，再选择「构建（本地）」或「构建（AI）」。", "")
        else:
            self._set_status("", "")

    def _last_played_text(self, work_id: str) -> str:
        """作品上次播放的集数；没有记录时为「还未播放」。"""
        entry = self._watch.work_last(work_id)
        if not entry:
            return "还未播放"
        label = str(entry.get("episode_label") or "").strip()
        return label or "正片"

    def _video_progress_text(self, work: dict, rel: str) -> str:
        """某个视频的上次播放进度（HH:MM:SS，默认 00:00:00）。"""
        root = str(work.get("path") or "").strip()
        if not root or not rel:
            return watch_mod.format_clock(0)
        return watch_mod.format_clock(self._watch.video_position(Path(root) / rel))

    def refresh_playback(self) -> None:
        """播放进度 / 上次播放集数变化后刷新列表列与资源明细。"""
        if not self._filling and isinstance(self._library, dict):
            self._refresh_works_tree()

    def _update_root_label(self) -> None:
        tv = self._tv_root or "（未配置）"
        movie = self._movie_root or "（未配置）"
        self.root_label.setText(
            f"番剧根目录：{tv}　·　剧场版根目录：{movie}\n"
            f"索引文件：{self._index_path}　·　根目录与索引位置在设置页修改"
        )

    def _install_library(self, library: dict | None) -> None:
        self._library = library
        self._work_by_id = {}
        if isinstance(library, dict):
            for work in library.get("works", []):
                if isinstance(work, dict) and work.get("id"):
                    self._work_by_id[work["id"]] = work
        self._update_summary()
        self._refresh_works_tree()

    def _update_summary(self) -> None:
        library = self._library
        if not isinstance(library, dict):
            self.summary.setText(f"索引：尚未构建（将写入 {self._index_path}）")
            return
        stats = library_mod.library_stats(library)
        cats = stats.get("by_category", {})
        tv_works = cats.get(library_mod.CATEGORY_TV, {}).get("works", 0)
        movie_works = cats.get(library_mod.CATEGORY_MOVIE, {}).get("works", 0)
        mode = "AI 构建" if library.get("build_mode") == "ai" else "本地构建"
        text = (
            f"索引：{library.get('built_at', '')} · {mode} · "
            f"番剧 {tv_works} 部 / 剧场版 {movie_works} 部 · "
            f"正片 {stats.get('episodes', 0)} 集 · 剧场版 {stats.get('movies', 0)} 部 · "
            f"CD {stats.get('cd_albums', 0)} 张 · 附属 {stats.get('accessories', 0)} 个 · "
            f"{_human(stats.get('total_size', 0))} · "
            f"元数据 {stats.get('metadata_matched', 0)}/{stats.get('works', 0)}"
        )
        warnings = library.get("warnings") or []
        if warnings:
            text += f" · {len(warnings)} 条构建警告"
        self.summary.setText(text)

    # ------------------------------------------------------------------ 列表与筛选

    def _refresh_works_tree(self, *_args) -> None:
        if self._filling:
            return
        library = self._library
        query = self.search_edit.text().strip()
        category = self.category_combo.currentData() or "all"
        works = library_mod.search_works(library, query, category=category) if library else []
        total = len(library.get("works", [])) if library else 0
        if not query and category == "all":
            self.filter_label.setText(f"共 {total} 部" if total else "")
        else:
            self.filter_label.setText(f"匹配 {len(works)} / {total} 部")

        keep_id = self._selected_id
        self._filling = True
        self.works_tree.clear()
        target_item: QTreeWidgetItem | None = None
        for work in works:
            stats = work.get("stats") or {}
            last_text = self._last_played_text(str(work.get("id") or ""))
            item = QTreeWidgetItem(
                [
                    str(work.get("title", "")),
                    str(work.get("category_label", "")),
                    _meta_column(work),
                    _resources_text(stats),
                    _human(stats.get("total_size", 0)),
                    (
                        f"{stats.get('subtitle_video_count', 0)}/{stats.get('video_count', 0)} 有字幕"
                        if stats.get("video_count")
                        else "—"
                    ),
                    last_text,
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, work.get("id"))
            meta = work.get("metadata") or {}
            tip_lines = [str(work.get("path", ""))]
            last_entry = self._watch.work_last(str(work.get("id") or ""))
            if last_entry:
                tip_lines.append(
                    f"上次播放：{last_text}（"
                    f"{watch_mod.format_clock(last_entry.get('position_ms', 0))} / "
                    f"{watch_mod.format_clock(last_entry.get('duration_ms', 0))}）"
                )
            else:
                tip_lines.append("上次播放：还未播放")
            if isinstance(meta, dict) and meta.get("id"):
                tip_lines.append(f"Bangumi #{meta['id']} · {meta.get('name_cn') or ''} / {meta.get('name') or ''}")
                if meta.get("date"):
                    tip_lines.append(f"年份：{meta['date']}")
            if work.get("ai"):
                ai = work["ai"]
                bits = [f"{k}={ai[k]}" for k in ("title_zh", "title_ja", "title_romaji", "title_en") if ai.get(k)]
                if bits:
                    tip_lines.append("AI：" + " · ".join(bits))
            if stats.get("unknown_count"):
                tip_lines.append(f"有 {stats['unknown_count']} 个未知类型视频，可用「构建（AI）」纠正")
            tip = "\n".join(tip_lines)
            for column in range(len(WORK_COLUMNS)):
                item.setToolTip(column, tip)
            self.works_tree.addTopLevelItem(item)
            if keep_id is not None and work.get("id") == keep_id:
                target_item = item
        if target_item is None and self.works_tree.topLevelItemCount() > 0:
            target_item = self.works_tree.topLevelItem(0)
        if target_item is not None:
            self.works_tree.setCurrentItem(target_item)
        self._filling = False
        self._on_work_selected()

    def _selected_work(self) -> dict | None:
        item = self.works_tree.currentItem()
        if item is None:
            return None
        work_id = item.data(0, Qt.ItemDataRole.UserRole)
        return self._work_by_id.get(work_id)

    def _on_work_selected(self, *_args) -> None:
        if self._filling:
            return
        work = self._selected_work()
        self._selected_id = work.get("id") if work else None
        self._fill_detail(work)
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self._busy
        self.scan_btn.setEnabled(not busy)
        self.build_local_btn.setEnabled(not busy)
        self.build_ai_btn.setEnabled(not busy)
        has_library = isinstance(self._library, dict)
        self.meta_btn.setEnabled(not busy and has_library)
        work = self._selected_work()
        self.meta_manage_btn.setEnabled(not busy and has_library and work is not None)
        self.open_btn.setEnabled(not busy and work is not None)
        self.search_edit.setEnabled(not busy)
        self.category_combo.setEnabled(not busy)

    def _fill_detail(self, work: dict | None) -> None:
        self.detail_tree.clear()
        if work is None:
            self.detail_title.setText("资源明细（选择一部作品）")
            return
        resources = work.get("resources") or []
        accessories = work.get("accessories") or []
        self.detail_title.setText(
            f"资源明细：{work.get('title', '')}　·　{len(resources)} 项资源 / {len(accessories)} 个附属文件"
        )
        base_path = Path(str(work.get("path", "")))

        def _open_target(rel: str) -> str:
            try:
                target = (base_path / rel) if rel and rel != "." else base_path
                if target.is_dir():
                    return str(target)
                return str(target.parent)
            except Exception:  # noqa: BLE001
                return str(base_path)

        for resource in resources:
            kind = resource.get("kind")
            if kind == "video":
                rel = str(resource.get("rel", ""))
                progress = self._video_progress_text(work, rel)
                item = QTreeWidgetItem(
                    [
                        str(resource.get("type_label", "")),
                        rel,
                        _human(resource.get("size", 0)),
                        f"{resource.get('label', '')} · {_video_desc(resource)}".strip(" ·"),
                        progress,
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, _open_target(rel))
                item.setToolTip(1, rel)
                item.setToolTip(4, f"上次播放进度：{progress}")
                self.detail_tree.addTopLevelItem(item)
                for sub in resource.get("external_subtitles") or []:
                    labels = "".join(sub.get("labels") or []) or "未标注"
                    flags = " / ".join(sub.get("flags") or [])
                    desc = f"{labels} · {str(sub.get('ext', '')).lstrip('.').upper()}"
                    if flags:
                        desc += f" · {flags}"
                    child = QTreeWidgetItem(
                        ["外挂字幕", str(sub.get("rel", "")), _human(sub.get("size", 0)), desc, "—"]
                    )
                    child.setData(0, Qt.ItemDataRole.UserRole, _open_target(str(sub.get("rel", ""))))
                    item.addChild(child)
                for side in resource.get("audio_sidecars") or []:
                    child = QTreeWidgetItem(
                        [
                            "独立音轨",
                            str(side.get("rel", "")),
                            _human(side.get("size", 0)),
                            str(side.get("channels") or ""),
                            "—",
                        ]
                    )
                    child.setData(0, Qt.ItemDataRole.UserRole, _open_target(str(side.get("rel", ""))))
                    item.addChild(child)
            elif kind == "cd":
                rel = str(resource.get("rel", ""))
                desc = f"{resource.get('track_count', 0)} 首"
                if rel and rel != ".":
                    desc += f" · {rel}"
                item = QTreeWidgetItem(
                    [
                        "CD/音乐专辑",
                        str(resource.get("name", "")),
                        _human(resource.get("size", 0)),
                        desc,
                        "—",
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, _open_target(rel if rel != "." else ""))
                item.setToolTip(1, rel)
                self.detail_tree.addTopLevelItem(item)
                for track in resource.get("tracks") or []:
                    child = QTreeWidgetItem(
                        ["曲目", str(track.get("name", "")), _human(track.get("size", 0)), "", "—"]
                    )
                    child.setData(0, Qt.ItemDataRole.UserRole, _open_target(str(track.get("rel", ""))))
                    child.setToolTip(1, str(track.get("rel", "")))
                    item.addChild(child)
        for accessory in accessories:
            atype = accessory.get("type")
            desc = ""
            if accessory.get("attached_to"):
                desc = "归属专辑"
            elif atype in ("subtitle", "audio"):
                desc = "未归属"
            if accessory.get("channels"):
                desc = (desc + " · " if desc else "") + str(accessory["channels"])
            item = QTreeWidgetItem(
                [
                    str(accessory.get("type_label", "")),
                    str(accessory.get("rel", "")),
                    _human(accessory.get("size", 0)),
                    desc,
                    "—",
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, _open_target(str(accessory.get("rel", ""))))
            item.setToolTip(1, str(accessory.get("rel", "")))
            self.detail_tree.addTopLevelItem(item)

    def _open_detail_item(self, item: QTreeWidgetItem, _column: int) -> None:
        target = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(target, str) and target:
            self._open_path(target)

    # ------------------------------------------------------------------ 任务

    def _start_task(self, work, on_done, failure_prefix: str) -> None:
        holder: dict = {}

        def runner():
            return work(holder["task"].report)

        task = Task(runner)
        holder["task"] = task
        task.progress.connect(self._on_progress)
        task.finished.connect(on_done)
        task.failed.connect(
            lambda message, prefix=failure_prefix: self._on_failed(prefix, message)
        )
        task.finished.connect(lambda _value, t=task: self._forget(t))
        task.failed.connect(lambda _message, t=task: self._forget(t))
        self._tasks.append(task)
        task.start()

    def _forget(self, task: Task) -> None:
        if task in self._tasks:
            self._tasks.remove(task)

    def _on_progress(self, message: str) -> None:
        self._set_status(str(message), "")

    def _on_failed(self, prefix: str, message: str) -> None:
        self._set_busy(False)
        self._set_status(f"{prefix}：{message}", "error")
        self.console.write(f"{prefix}：{message}", "error")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_controls()

    def _echo(self, argv: list[str]) -> None:
        try:
            self.console.echo(argv)
        except Exception:  # noqa: BLE001 - 终端回显失败不影响操作
            pass

    # ------------------------------------------------------------------ 扫描

    def scan_now(self) -> None:
        if self._busy:
            return
        tv, movie = self._tv_root, self._movie_root
        if not tv and not movie:
            self._set_status("还没有配置番剧 / 剧场版根目录，请先点右上角「去设置…」。", "warn")
            return
        self._echo(["library", "scan"])
        self._set_busy(True)
        self._set_status("正在扫描两个根目录（只读）…", "")

        def work(report):
            return library_mod.scan(tv, movie, log=report)

        self._start_task(work, lambda result: self._on_scanned(result, (tv, movie)), "扫描失败")

    def _on_scanned(self, result: dict, sig: tuple[str, str]) -> None:
        self._set_busy(False)
        self._scan = result
        self._scan_sig = sig
        works = result.get("works") or []
        text = library_mod.scan_summary(result)
        problems = result.get("problems") or []
        if works:
            self._set_status(f"扫描完成（只读，未写入索引）：{text}", "warn" if problems else "ok")
        else:
            self._set_status(f"扫描完成，但没有找到作品：{text}", "warn")
        self.console.write(f"扫描完成（只读）：{text}", "ok" if works else "warn")
        for problem in problems:
            self.console.write(f"  {problem}", "warn")
        self._update_controls()

    # ------------------------------------------------------------------ 构建

    def build_now(self, mode: str) -> None:
        if self._busy:
            return
        tv, movie = self._tv_root, self._movie_root
        if not tv and not movie:
            self._set_status("还没有配置番剧 / 剧场版根目录，请先点右上角「去设置…」。", "warn")
            return
        llm_cfg = None
        if mode == "ai":
            llm_cfg = llm.LlmConfig(
                base_url=self.cfg.llm_base_url,
                model=self.cfg.llm_model,
                api_key=llm.resolve_key(self.cfg.llm_api_key),
                timeout=180,
                max_items=self.cfg.llm_max_items,
            )
            if not llm_cfg.ready:
                self._set_status(
                    "AI 构建需要先在「设置 → 在线 AI 服务」填写接口地址、模型与 API Key。",
                    "error",
                )
                self.console.write("AI 构建失败：尚未配置 AI 服务。", "error")
                return
        self._echo(["library", "build", "--mode", mode, "--yes"])
        self._set_busy(True)
        self._set_status("正在构建索引…" if mode == "local" else "正在构建索引（本地规则 → AI 整理）…", "")
        index_raw = self.cfg.library_index_path

        def work(report):
            # 每次构建都重新扫描磁盘：之前点过「扫描」或上一次构建缓存的 _scan 可能已过期，
            # 文件改名 / 移动 / 删除后复用旧扫描会写出指向旧路径的索引，甚至漏掉新文件。
            scan_result = library_mod.scan(tv, movie, log=report)
            if mode == "ai":
                report("本地规则解析完成，正在交给 AI 整理标题与未知类型…")
            else:
                report("正在解析容器字幕轨与配套文件…")
            existing = library_mod.load_index(index_raw)
            library = library_mod.build(
                scan_result,
                mode=mode,
                existing=existing,
                llm_cfg=llm_cfg,
                log=report,
            )
            saved = library_mod.save_index(library, index_raw)
            return library, saved, scan_result

        self._start_task(
            work,
            lambda result: self._on_built(result, (tv, movie)),
            "构建失败",
        )

    def _on_built(self, result, sig: tuple[str, str]) -> None:
        library, saved, scan_result = result
        self._set_busy(False)
        self._scan = scan_result
        self._scan_sig = sig
        self._index_path = Path(saved)
        self._install_library(library)
        stats = library_mod.library_stats(library)
        mode = "AI 构建" if library.get("build_mode") == "ai" else "本地构建"
        warnings = library.get("warnings") or []
        text = (
            f"{mode}完成：{stats.get('works', 0)} 部作品 · 正片 {stats.get('episodes', 0)} 集 · "
            f"剧场版 {stats.get('movies', 0)} 部 · CD {stats.get('cd_albums', 0)} 张 · "
            f"已写入 {saved}"
        )
        if warnings:
            text += f"（{len(warnings)} 条警告，详见终端）"
        self._set_status(text, "warn" if warnings else "ok")
        self.console.write(text, "warn" if warnings else "ok")
        for warning in warnings:
            self.console.write(f"  {warning}", "warn")
        self._update_controls()

    # ------------------------------------------------------------------ 在线元数据

    def fetch_meta_now(self) -> None:
        if self._busy:
            return
        if not isinstance(self._library, dict):
            self._set_status("还没有索引：请先扫描并构建。", "warn")
            return
        self._echo(["library", "fetch-meta", "--yes"])
        self._set_busy(True)
        self._set_status("正在从 Bangumi 拉取元数据…", "")
        index_raw = self.cfg.library_index_path

        def work(report):
            library = library_mod.load_index(index_raw) or self._library
            summary = library_mod.fetch_metadata(
                library,
                index_file=index_raw,
                only_missing=True,
                timeout=20,
                log=report,
            )
            saved = library_mod.save_index(library, index_raw)
            return library, summary, saved

        self._start_task(work, self._on_meta_done, "拉取元数据失败")

    def _on_meta_done(self, result) -> None:
        library, summary, saved = result
        self._set_busy(False)
        self._index_path = Path(saved)
        self._install_library(library)
        failed = summary.get("failed") or []
        unmatched = summary.get("unmatched") or []
        text = (
            f"元数据：匹配 {summary.get('matched', 0)} · 跳过 {summary.get('skipped', 0)} · "
            f"未匹配 {len(unmatched)} · 失败 {len(failed)}"
        )
        self._set_status(text, "warn" if (failed or unmatched) else "ok")
        self.console.write(text, "warn" if failed else "ok")
        if unmatched:
            self.console.write("  未匹配：" + "、".join(unmatched[:10]), "warn")
        for failure in failed[:5]:
            self.console.write(
                f"  失败：{failure.get('title')}（{failure.get('error')}）", "warn"
            )
        self._update_controls()

    def open_metadata_dialog(self) -> None:
        if self._busy:
            return
        work = self._selected_work()
        if work is None or not isinstance(self._library, dict):
            return
        self._open_meta_dialog_for(work)

    def _open_meta_dialog_for(self, work: dict) -> None:
        if self._busy or not isinstance(self._library, dict):
            return
        dialog = MetadataDialog(work, self._library, self._index_path, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.changed:
            return
        try:
            saved = library_mod.save_index(self._library, self.cfg.library_index_path)
        except OSError as exc:
            self._set_status(f"保存索引失败：{exc}", "error")
            self.console.write(f"保存索引失败：{exc}", "error")
            return
        self._index_path = saved
        self._install_library(self._library)
        message = dialog.result_message or "元数据已更新"
        self._set_status(message, "ok")
        self.console.write(message, "ok")
        self._update_controls()

    # ------------------------------------------------------------------ 外部跳转

    def focus_work(self, work_id: str) -> bool:
        """选中指定作品并滚到可见位置（动漫仓库双击卡片跳转过来时调用）。"""
        if not isinstance(self._library, dict) or work_id not in self._work_by_id:
            return False
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self.category_combo.blockSignals(True)
        all_index = self.category_combo.findData("all")
        self.category_combo.setCurrentIndex(all_index if all_index >= 0 else 0)
        self.category_combo.blockSignals(False)
        self._selected_id = work_id
        self._refresh_works_tree()
        item = self.works_tree.currentItem()
        if item is not None:
            self.works_tree.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
            self.works_tree.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    # ------------------------------------------------------------------ 打开目录

    def _open_path(self, path: str) -> None:
        target = Path(path)
        if not target.exists():
            self._set_status(f"路径不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def open_selected_dir(self) -> None:
        work = self._selected_work()
        if work is None:
            return
        self._open_path(str(work.get("path", "")))
