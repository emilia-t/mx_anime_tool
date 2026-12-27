"""主窗口（夜航 · 剪辑台）：顶栏 / 左侧图标轨 / 中央工作区 / 右侧终端坞。

工作区用 QStackedWidget 切换各工具页；内容区与右侧终端坞之间是一条可拖动的
分隔条（GripSplitter），宽度比例随窗口大小保持并把终端宽度记在配置里。
顶栏与左侧图标轨固定，内容区 + 终端放在可滚动舞台（stage）里：
界面放大后窗口始终贴合屏幕，舞台保持 1440 设计宽度不再压缩，放不下的部分由
滚动条承接（200% 起图标轨自动压紧、250% 起隐藏标签，设置入口与主题开关始终可见）。
左侧图标轨顶部的按钮可把菜单从 76px 动画展开到 248px，展开后显示完整功能名称与简述；
左下角的主题开关在黑夜 / 白天两套样式间切换。
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, app
from ..cli.main import run as run_command
from ..core import bookmarks as bookmarks_mod
from ..core import config as config_mod
from ..core import library as library_mod
from ..core import watch as watch_mod
from . import theme
from .ainame_view import AiRenameView
from .anime_view import AnimeView
from .bookmark_view import BookmarkView
from .console import ConsoleWidget
from .library_cards import WarehouseView, display_title
from .library_detail import WorkDetailPanel
from .library_view import LibraryView
from .player_view import PlayerView
from .rename_view import RenameView
from .settings_view import SettingsView
from .split_view import SplitView
from .subcheck_view import SubcheckView
from .subextract_view import SubextractView
from .subsearch_dialog import open_dialog
from .widgets import GripSplitter, IconRail, RunPanel, TopBar

# key -> (面包屑序号, 标题)
TOOL_CRUMBS: dict[str, tuple[str, str]] = {
    "rename": ("01", "字幕文件批量重命名"),
    "ainame": ("02", "文件批量重命名AI"),
    "split": ("03", "多语言字幕批量拆分"),
    "subcheck": ("04", "MKV剧集字幕检查"),
    "subextract": ("05", "MKV内嵌字幕提取"),
    "anime": ("06", "动漫番剧搜索下载"),
    "library": ("07", "动漫管理"),
    "warehouse": ("08", "动漫仓库"),
    "bookmarks": ("09", "书签管理"),
    "settings": ("", "设置"),
}


class MainWindow(QMainWindow):
    DOCK_DEFAULT = 348
    DOCK_MIN = 300
    DOCK_MAX = 680
    CONTENT_MIN = 560
    # 自动保存播放进度的间隔（毫秒）
    WATCH_AUTOSAVE_MS = 6000
    # 100% 时「工作区 + 终端坞」的默认逻辑宽度（与 1440 窗口一致）；放大后舞台保持这个宽度，
    # 不再压缩布局，而是由外层滚动条承接超出窗口的部分。
    DESIGN_BODY_W = 1440 - IconRail.WIDTH
    # 舞台（内容区 + 终端坞）完整排开的最小高度
    BODY_MIN_H = 509

    def __init__(self) -> None:
        super().__init__()
        self.cfg = config_mod.Config.load()
        # 观看历史与播放进度（界面各页面共用同一个内存实例，落盘做节流）
        self.watch = watch_mod.WatchStore(
            save_history=bool(getattr(self.cfg, "player_save_history", True)),
            history_limit=watch_mod.normalize_history_limit(
                getattr(self.cfg, "player_history_limit", watch_mod.HISTORY_LIMIT)
            ),
        )
        # 视频书签与标签（配置里的默认标签颜色覆盖随配置走，书签 / 自定义标签落盘到 bookmarks.json）
        self.bookmarks = bookmarks_mod.BookmarkStore(cfg=self.cfg)
        # 每 6 秒自动保存所有正在播放的视频进度（暂停 / 关闭视频 / 退出时另立即保存）
        self._watch_timer = QTimer(self)
        self._watch_timer.setSingleShot(False)
        self._watch_timer.setInterval(self.WATCH_AUTOSAVE_MS)
        self._watch_timer.timeout.connect(self._autosave_playback)
        self._watch_timer.start()
        # 本次启动实际生效的界面缩放（设置页里改完要重启才会变，所以和配置分开记）
        self._active_scale = config_mod.normalize_ui_scale(
            getattr(self.cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        )

        self.setWindowTitle(f"mx_anime_tool {__version__}")
        init_w, init_h, min_w, min_h = self._initial_window_size()
        self.resize(init_w, init_h)
        self.setMinimumSize(min_w, min_h)

        # ---------------- 终端坞（先建 console，各页面都要往里写） ----------------
        self.console = ConsoleWidget(self)
        self.console.submitted.connect(self._on_command)

        self.rename_view = RenameView(self.console, self.cfg, self)
        self.rename_view.settings_requested.connect(self._open_settings)
        self.rename_view.run_changed.connect(self._on_run_state)
        self.ainame_view = AiRenameView(self.console, self.cfg, self)
        self.ainame_view.settings_requested.connect(self._open_settings)
        self.split_view = SplitView(self.console, self.cfg, self)
        self.subcheck_view = SubcheckView(self.console, self.cfg, self)
        self.subextract_view = SubextractView(self.console, self.cfg, self)
        self.anime_view = AnimeView(self.console, self.cfg, self)
        self.anime_view.settings_requested.connect(self._open_settings)
        self.library_view = LibraryView(self.console, self.cfg, self, watch=self.watch)
        self.library_view.settings_requested.connect(self._open_settings)
        # 离屏/正常运行都保持绝对路径；下面各页面要用文件路径做比较
        self.warehouse_view = WarehouseView(self.console, self.cfg, self, watch=self.watch)
        self.warehouse_view.open_in_library.connect(self._open_library_work)
        self.warehouse_view.history_activated.connect(self._resume_history_entry)
        self.bookmark_view = BookmarkView(
            self.console,
            self.cfg,
            self,
            bookmarks=self.bookmarks,
            catalog_provider=self._bookmark_video_catalog,
        )
        self.bookmark_view.play_requested.connect(self._play_bookmark)
        self.bookmark_view.bookmarks_changed.connect(self._on_bookmarks_changed)
        self.settings_view = SettingsView(
            self.cfg,
            self.console,
            self,
            active_scale=self._active_scale,
            watch=self.watch,
        )
        self.settings_view.watch_changed.connect(self._on_watch_settings_changed)
        self.settings_view.player_changed.connect(self._on_player_settings_changed)

        # 顶部播放标签页：每个播放页都是一个独立的 PlayerView（可多开、常驻运行）
        self._players: dict[str, PlayerView] = {}
        self._player_seq = 0
        self._active_player_id = ""
        self._fullscreen_player_id = ""
        self._was_maximized = False

        self.stack = QStackedWidget(self)
        self.stack.setMinimumWidth(self.CONTENT_MIN)
        self._views: tuple[QWidget, ...] = (
            self.rename_view,
            self.ainame_view,
            self.split_view,
            self.subcheck_view,
            self.subextract_view,
            self.anime_view,
            self.library_view,
            self.warehouse_view,
            self.bookmark_view,
            self.settings_view,
        )
        self._tool_pages: dict[str, QWidget] = {
            "rename": self.rename_view,
            "ainame": self.ainame_view,
            "split": self.split_view,
            "subcheck": self.subcheck_view,
            "subextract": self.subextract_view,
            "anime": self.anime_view,
            "library": self.library_view,
            "warehouse": self.warehouse_view,
            "bookmarks": self.bookmark_view,
            "settings": self.settings_view,
        }
        self._last_tool_key = "rename"
        for page in self._views:
            self.stack.addWidget(page)
        self.stack.setCurrentWidget(self.rename_view)

        self.rail = IconRail(self)
        self.rail.chosen.connect(self._on_tool)
        self.rail.select_key("rename")

        self.topbar = TopBar(self)
        # 播放标签点击切换播放页、× 关闭；右键可关闭其他
        self.topbar.tabs.activated.connect(self._on_player_tab_activated)
        self.topbar.tabs.close_requested.connect(self._close_player_tab)
        self.topbar.tabs.close_others_requested.connect(self._close_other_players)

        # ---------------- 右侧终端坞 ----------------
        self.run_panel = RunPanel(self)
        self.dock_split = QSplitter(Qt.Orientation.Vertical, self)
        self.dock_split.setObjectName("dockSplit")
        self.dock_split.setHandleWidth(1)
        self.dock_split.setChildrenCollapsible(False)
        self.dock_split.addWidget(self.console)
        self.dock_split.addWidget(self.run_panel)
        self.dock_split.setStretchFactor(0, 0)
        self.dock_split.setStretchFactor(1, 1)
        term_h = int(getattr(self.cfg, "console_height", 360) or 360)
        if term_h < 300:
            term_h = 360
        self._term_h = min(term_h, 560)
        self.dock_split.setSizes([self._term_h, 900 - self._term_h])

        self.dock = QWidget(self)
        self.dock.setObjectName("dock")
        self.dock.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.dock.setMinimumWidth(self.DOCK_MIN)
        self.dock.setMaximumWidth(self.DOCK_MAX)
        dock_layout = QVBoxLayout(self.dock)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.setSpacing(0)
        dock_layout.addWidget(self._build_dock_head())
        dock_layout.addWidget(self.dock_split, 1)

        # 动漫仓库的作品详情抽屉：与终端坞同尺寸覆盖其上，选中卡片时从右滑入
        self.detail_panel = WorkDetailPanel(self.dock, watch=self.watch)
        self.warehouse_view.work_selected.connect(self._on_warehouse_work_selected)
        self.warehouse_view.metadata_changed.connect(self._on_warehouse_metadata_changed)
        self.detail_panel.open_dir_requested.connect(self.warehouse_view.open_path)
        self.detail_panel.edit_meta_requested.connect(self.warehouse_view.edit_metadata)
        self.detail_panel.open_in_library_requested.connect(self._open_library_work)
        self.detail_panel.play_requested.connect(self._play_warehouse_work)
        self.detail_panel.play_video_requested.connect(self._play_warehouse_video)
        self.detail_panel.search_sub_requested.connect(self._search_warehouse_subtitles)
        self.detail_panel.season_requested.connect(self._switch_warehouse_season)

        # ---------------- 内容区 + 终端坞：可拖动调宽 ----------------
        self.body_split = GripSplitter(Qt.Orientation.Horizontal, self)
        self.body_split.setObjectName("bodySplit")
        self.body_split.other_name = "终端"
        self.body_split.addWidget(self.stack)
        self.body_split.addWidget(self.dock)
        self.body_split.setStretchFactor(0, 1)
        self.body_split.setStretchFactor(1, 0)
        self.body_split.setCollapsible(0, False)
        self.body_split.setCollapsible(1, False)
        self.body_split.reset_requested.connect(self._reset_dock_width)
        self._dock_width = self._clamp_dock_width(
            int(getattr(self.cfg, "dock_width", self.DOCK_DEFAULT) or self.DOCK_DEFAULT)
        )
        self._dock_restored = False
        self.body_split.setSizes([1440 - IconRail.WIDTH - self._dock_width, self._dock_width])

        # ---------------- 固定顶栏 / 图标轨 + 可滚动的中间舞台 ----------------
        self.stage = QWidget(self)
        self.stage.setObjectName("stage")
        self.stage.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        base_stage_w = self.CONTENT_MIN + self.DOCK_MIN + 7
        self.stage.setMinimumSize(
            self.DESIGN_BODY_W
            if self._active_scale > config_mod.UI_SCALE_DEFAULT
            else base_stage_w,
            self.BODY_MIN_H,
        )
        stage_layout = QHBoxLayout(self.stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        stage_layout.setSpacing(0)
        stage_layout.addWidget(self.body_split)

        self.stage_scroll = QScrollArea(self)
        self.stage_scroll.setObjectName("stageScroll")
        self.stage_scroll.setWidgetResizable(True)
        self.stage_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.stage_scroll.setWidget(self.stage)
        self.stage_scroll.viewport().setAutoFillBackground(False)

        body = QWidget(self)
        row = QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.rail, 0)
        row.addWidget(self.stage_scroll, 1)

        root = QWidget(self)
        column = QVBoxLayout(root)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.topbar, 0)
        column.addWidget(body, 1)
        self.setCentralWidget(root)

        # ---------------- 主题开关（左下角） ----------------
        self.theme_switch = self.rail.theme_switch
        self._mode = "light" if getattr(self.cfg, "ui_mode", "dark") == "light" else "dark"
        self.theme_switch.sync_state(self._mode == "light")
        if theme.current_mode() != self._mode:
            theme.set_mode(self._mode)
            self._refresh_theme_all()
        self.theme_switch.toggled.connect(self._on_switch_toggled)

        # ---------------- 快捷键与开场白 ----------------
        shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        shortcut.activated.connect(self.console.focus_input)
        esc_shortcut = QShortcut(QKeySequence("Esc"), self)
        esc_shortcut.activated.connect(self._exit_fullscreen_if_any)
        f11_shortcut = QShortcut(QKeySequence("F11"), self)
        f11_shortcut.activated.connect(self._toggle_active_fullscreen)

        self.console.write(f"mx_anime_tool {__version__} · 命令行与界面共用同一内核", "muted")
        if self._active_scale != config_mod.UI_SCALE_DEFAULT:
            self.console.write(f"界面大小：{self._active_scale}% 缩放", "muted")
        self.console.write("输入 help 查看用法，Ctrl+K 聚焦终端", "muted")
        self._on_tool("rename")

    # ------------------------------------------------------------------ 布局

    def _initial_window_size(self) -> tuple[int, int, int, int]:
        """返回 (初始宽, 初始高, 最小宽, 最小高)。

        默认 1440×900；屏幕可用区不够大或界面放大时按可用区收紧，保证整扇窗口
        （包括左下角设置入口与主题开关）留在屏幕里（availableGeometry 已是逻辑像素）。
        放不下的内容由舞台滚动条承接，因此 300% 时窗口也不必再撑到 960×560。
        """
        init_w, init_h, min_w, min_h = 1440, 900, 1160, 720
        screen = QApplication.primaryScreen()
        if screen is None:
            return init_w, init_h, min_w, min_h
        avail = screen.availableGeometry()
        if avail.width() <= 0 or avail.height() <= 0:
            return init_w, init_h, min_w, min_h
        fit_w = max(360, avail.width() - 24)
        fit_h = max(260, avail.height() - 44)
        return (
            min(init_w, fit_w),
            min(init_h, fit_h),
            min(min_w, fit_w),
            min(min_h, fit_h),
        )

    def _build_dock_head(self) -> QWidget:
        head = QWidget(self.dock)
        head.setObjectName("dockHead")
        head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        head.setFixedHeight(44)

        title = QLabel("命令终端", head)
        title.setObjectName("dockTitle")

        self.live_label = QLabel(head)
        self.live_label.setObjectName("dockLive")
        self.live_label.setTextFormat(Qt.TextFormat.RichText)

        kbd = QLabel("Ctrl+K", head)
        kbd.setObjectName("dockKbd")
        kbd.setToolTip("聚焦终端输入框")

        layout = QHBoxLayout(head)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(self.live_label)
        layout.addStretch(1)
        layout.addWidget(kbd)
        self._refresh_dock_head()
        return head

    def _refresh_dock_head(self) -> None:
        self.live_label.setText(
            f"<span style='color:{theme.DOCK_LIVE_DOT}'>●</span>&nbsp;实时回显"
        )

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if not self._dock_restored:
            self._dock_restored = True
            self._apply_dock_width(self._dock_width)

    def _clamp_dock_width(self, width: int) -> int:
        return max(self.DOCK_MIN, min(self.DOCK_MAX, int(width)))

    def _splitter_total(self) -> int:
        sizes = self.body_split.sizes()
        total = sum(sizes) if sizes else 0
        if total <= 0:
            total = max(self.width(), 1440) - IconRail.WIDTH
        return total

    def _apply_dock_width(self, width: int) -> None:
        total = self._splitter_total()
        if total <= 0:
            return
        maximum = max(self.DOCK_MIN, min(self.DOCK_MAX, total - self.CONTENT_MIN))
        dock_w = max(self.DOCK_MIN, min(maximum, int(width)))
        self.body_split.setSizes([total - dock_w, dock_w])

    def _reset_dock_width(self) -> None:
        self._apply_dock_width(self.DOCK_DEFAULT)
        self._dock_width = self.DOCK_DEFAULT
        self.cfg.dock_width = self.DOCK_DEFAULT

    def dock_width(self) -> int:
        sizes = self.body_split.sizes()
        return int(sizes[1]) if len(sizes) >= 2 else self.dock.width()

    # ------------------------------------------------------------------ 主题

    def _on_switch_toggled(self, checked: bool) -> None:
        self.set_ui_mode("light" if checked else "dark")

    def set_ui_mode(self, mode: str) -> None:
        """切换白天 / 黑夜模式：重刷全局样式与各页已渲染的颜色。"""
        mode = "light" if mode == "light" else "dark"
        if mode == self._mode:
            self.theme_switch.sync_state(mode == "light")
            return
        self._mode = mode
        self.cfg.ui_mode = mode
        theme.set_mode(mode)
        self.theme_switch.sync_state(mode == "light")
        self._refresh_theme_all()
        self.console.write(f"界面已切换为{theme.MODES_LABEL[mode]}", "muted")
        try:
            self.cfg.save()
        except OSError:
            pass

    def toggle_theme(self) -> None:
        self.set_ui_mode("light" if self._mode == "dark" else "dark")

    def _refresh_theme_all(self) -> None:
        self.topbar.refresh_theme()
        self.rail.refresh_theme()
        self._refresh_dock_head()
        self.body_split.refresh_theme()
        self.console.refresh_theme()
        self.run_panel.refresh_theme()
        panel = getattr(self, "detail_panel", None)
        if panel is not None:
            panel.refresh_theme()
        for view in self._views:
            refresh = getattr(view, "refresh_theme", None)
            if callable(refresh):
                refresh()
        for player in self._players.values():
            player.refresh_theme()
        self.update()

    # ------------------------------------------------------------------ 导航

    def _on_tool(self, key: str) -> None:
        spec = app.find(key)
        page = self._tool_pages.get(key)
        if page is None:
            return
        # 离开设置页时若有未保存的改动，先自动保存再切换
        if key != "settings" and self.stack.currentWidget() is self.settings_view:
            self.settings_view.autosave_on_leave()
        if self._fullscreen_player_id:
            self._exit_player_fullscreen()
        # 切页时立即收起作品详情抽屉（不播动效）；回到仓库页后单击卡片可再次滑入
        panel = getattr(self, "detail_panel", None)
        if panel is not None:
            panel.snap_hide()
        if key == "anime":
            self.anime_view.refresh_settings()
        elif key == "library":
            self.library_view.refresh_settings()
        elif key == "warehouse":
            self.warehouse_view.refresh_settings()
        elif key == "bookmarks":
            self.bookmark_view.reload_from_store()
        elif key == "settings":
            self.settings_view.reload()
        self._last_tool_key = key
        self._active_player_id = ""
        self.topbar.tabs.set_active(None)
        self.stack.setCurrentWidget(page)
        self.rail.select_key(key)

        index, title = TOOL_CRUMBS.get(key, ("", spec.name if spec else key))
        self.topbar.set_crumb(index, title)
        if key == "rename":
            self.run_panel.set_state(self.rename_view.run_state())
        else:
            self.run_panel.set_overview(title)

    def _on_run_state(self, state: dict) -> None:
        if self.stack.currentWidget() is self.rename_view:
            self.run_panel.set_state(state)

    def _open_settings(self) -> None:
        self._on_tool("settings")

    def _open_library_work(self, work_id: str) -> None:
        """动漫仓库双击 / 右键「查看资源明细」→ 切到动漫管理页并选中该作品。"""
        self._on_tool("library")
        self.library_view.focus_work(work_id)

    def _resume_last_episode_enabled(self) -> bool:
        """播放器设置「自动跳转至上次播放集数」：关闭后立即播放总从第 1 集开始。"""
        return bool(getattr(self.cfg, "player_resume_episode", True))

    def _playback_target_for(
        self,
        work: dict,
        preferred: Path | None,
        episode_label: str = "",
        *,
        allow_first: bool = True,
    ) -> Path | None:
        """定位作品里要播放的视频：先认上次路径，文件改名 / 移动后按集号标签找当前文件。"""
        if preferred is not None and str(preferred) not in ("", "."):
            try:
                if preferred.is_file():
                    return preferred
            except OSError:
                pass
        episodes = library_mod.work_episodes(work)
        label = str(episode_label or "").strip()
        if label:
            for item in episodes:
                if str(item.get("label") or "").strip() == label:
                    candidate = Path(str(item.get("path") or ""))
                    try:
                        if candidate.is_file():
                            return candidate
                    except OSError:
                        pass
        if allow_first:
            for item in episodes:
                candidate = Path(str(item.get("path") or ""))
                try:
                    if candidate.is_file():
                        return candidate
                except OSError:
                    pass
            return library_mod.play_target(work)
        return None

    def _play_warehouse_work(self, work_id: str) -> None:
        """详情页「立即播放」：开启时续播上次那一集，关闭时总从正片第 1 集开始。"""
        work = self.warehouse_view.work(work_id)
        if work is None:
            self.console.write(
                "播放失败：作品不在当前索引里；请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        target: Path | None = None
        last = self.watch.work_last(work_id) if self._resume_last_episode_enabled() else None
        if last:
            last_path = Path(str(last.get("path") or ""))
            allowed = {
                os.path.normcase(str(p))
                for p in library_mod.work_video_paths(work, existing_only=True)
            }
            try:
                if str(last_path) and os.path.normcase(str(last_path)) in allowed and last_path.is_file():
                    target = last_path
            except OSError:
                target = None
            if target is None:
                # 视频被改名 / 移动进子目录：按上次集号在当前作品里重新定位对应文件
                target = self._playback_target_for(
                    work,
                    None,
                    str(last.get("episode_label") or ""),
                    allow_first=False,
                )
        if target is None:
            target = library_mod.play_target(work)
        if target is None:
            self.console.write(
                "这部作品下没有可播放的视频文件；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        self._open_playback_tab(work, target)

    def _play_warehouse_video(self, work_id: str, path: str) -> None:
        """详情页双击某个视频文件：直接用内置播放器打开该视频（新建播放标签）。"""
        work = self.warehouse_view.work(work_id)
        if work is None:
            self.console.write(
                "播放失败：作品不在当前索引里；请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        target = Path(str(path or ""))
        try:
            exists = bool(str(path or "").strip()) and target.is_file()
        except OSError:
            exists = False
        if not exists:
            self.console.write(
                f"播放失败：视频文件不存在：{target}；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        self._open_playback_tab(work, target)

    def _resume_history_entry(self, work_id: str, path: str) -> None:
        """点击动漫仓库「观看历史」条目：打开对应作品并继续播放该集。

        文件改名 / 移动后旧路径会失效：若作品仍在索引里，按记录的上次集号重新定位
        当前文件，不让历史卡片因为路径变化就完全播不了。
        """
        work = self.warehouse_view.work(work_id)
        if work is None:
            self.console.write(
                "观看历史里的作品已不在当前索引中，无法继续播放；"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        last = self.watch.work_last(work_id) or {}
        target = self._playback_target_for(
            work, Path(str(path or "")), str(last.get("episode_label") or "")
        )
        if target is None:
            self.console.write(
                f"观看历史里的视频文件不存在：{path}；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        self.warehouse_view.select_work(work_id)
        self._open_playback_tab(work, target)

    # ------------------------------------------------------------------ 播放标签页

    def _open_playback_tab(
        self,
        work: dict,
        target: Path,
        *,
        start_ms: int | None = None,
        meta: dict | None = None,
    ) -> None:
        """从仓库 / 书签管理点播放：新建独立 PlayerView 并在顶栏添加标签。"""
        if self._fullscreen_player_id:
            self._exit_player_fullscreen()
        play_meta = dict(meta) if meta is not None else self._bookmark_meta_for(work, target)
        work_title = display_title(work) or target.stem
        episodes = library_mod.work_episodes(work)
        for item in episodes:
            item["resume_ms"] = self.watch.video_position(str(item.get("path") or ""))
        target_key = os.path.normcase(str(target))
        if not any(
            os.path.normcase(str(item.get("path") or "")) == target_key
            for item in episodes
        ):
            episodes.insert(
                0,
                {
                    "path": str(target),
                    "label": "正片",
                    "name": target.name,
                    "resume_ms": self.watch.video_position(target),
                },
            )
        if not episodes:
            self.console.write(
                "这部作品下没有可播放的视频文件；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return

        self._player_seq += 1
        player_id = f"player-{self._player_seq}"
        view = PlayerView(self.console, self.cfg, self, bookmarks=self.bookmarks)
        self._players[player_id] = view
        self.stack.addWidget(view)
        view.playback_state_changed.connect(
            lambda state, pid=player_id: self._on_player_state_changed(pid, state)
        )
        view.tab_title_changed.connect(
            lambda title, tip, pid=player_id: self._on_player_tab_title(pid, title, tip)
        )
        view.fullscreen_requested.connect(
            lambda on, pid=player_id: self._on_player_fullscreen_requested(pid, on)
        )
        view.progress_changed.connect(self._on_player_progress)
        view.video_changed.connect(
            lambda path, label, pid=player_id: self._on_player_video_changed(
                pid, path, label
            )
        )
        view.bookmarks_changed.connect(self._on_bookmarks_changed)

        start_item = next(
            (
                item
                for item in episodes
                if os.path.normcase(str(item.get("path") or "")) == target_key
            ),
            episodes[0],
        )
        label = str(start_item.get("label") or "").strip()
        tab_title = (
            f"{work_title} · {label}"
            if label and label not in ("当前视频", "正片")
            else work_title
        )
        self.topbar.tabs.add_tab(
            player_id,
            tab_title,
            tooltip=f"{tab_title}\n{target}\n点击切换 / 点 × 关闭",
            state="loading",
        )
        self._activate_player(player_id)
        if not view.open_playlist(
            work_title,
            episodes,
            target,
            work_id=str(work.get("id") or ""),
            meta=play_meta,
            start_ms=start_ms,
        ):
            self.console.write("播放失败：无法打开视频。", "error")

    # ------------------------------------------------------------------ 书签

    def _bookmark_meta_for(self, work: dict | None, target: Path | None) -> dict:
        """从作品索引计算书签分组元信息（动漫 → 季 → 集）。"""
        work = work if isinstance(work, dict) else {}
        ai = work.get("ai") if isinstance(work.get("ai"), dict) else {}
        series_title = str(work.get("series_title") or "").strip()
        title = str(work.get("title") or "").strip()
        folder = str(work.get("folder") or "").strip()
        if series_title:
            anime = series_title
        else:
            anime = (
                str(ai.get("title_zh") or "").strip()
                or title
                or folder
                or (target.parent.name if target is not None else "")
                or (target.stem if target is not None else "")
            )
        season_label = str(work.get("season_label") or "").strip()
        category = str(work.get("category") or "").strip()
        try:
            season_index = int(work.get("season_index") or 0)
        except (TypeError, ValueError):
            season_index = 0
        if season_label:
            season = season_label
        elif category == "movie":
            season = "剧场版"
        else:
            season = "第1季"
        if season_index <= 0:
            try:
                season_number = int(work.get("season") or 0)
            except (TypeError, ValueError):
                season_number = 0
            season_index = season_number if season_number > 0 else 1
        episode = ""
        if target is not None and work:
            for item in library_mod.work_episodes(work):
                try:
                    if os.path.normcase(str(item.get("path") or "")) == os.path.normcase(
                        str(target)
                    ):
                        episode = str(item.get("label") or "").strip()
                        break
                except OSError:
                    continue
        return {
            "anime": anime or "未分类动漫",
            "season": season,
            "season_index": season_index,
            "episode": episode or (target.name if target is not None else ""),
            "work_id": str(work.get("id") or ""),
        }

    def _bookmark_video_catalog(self) -> list[dict]:
        """书签管理页「编辑书签」可选的视频目录（来自当前动漫索引）。"""
        lib = self.warehouse_view.library()
        if not isinstance(lib, dict):
            lib = library_mod.load_index(self.cfg.library_index_path)
        entries: list[dict] = []
        if not isinstance(lib, dict):
            return entries
        for work in lib.get("works") or []:
            if not isinstance(work, dict):
                continue
            for episode in library_mod.work_episodes(work):
                path = str(episode.get("path") or "")
                if not path:
                    continue
                meta = self._bookmark_meta_for(work, Path(path))
                entries.append(
                    {
                        "path": path,
                        "anime": meta["anime"],
                        "season": meta["season"],
                        "season_index": meta["season_index"],
                        "episode": str(episode.get("label") or meta["episode"]),
                        "work_id": meta["work_id"],
                        "name": str(episode.get("name") or ""),
                    }
                )
        return entries

    def _find_work_for_video(self, path: Path, work_id: str = "") -> dict | None:
        lib = self.warehouse_view.library()
        if not isinstance(lib, dict):
            lib = library_mod.load_index(self.cfg.library_index_path)
        if not isinstance(lib, dict):
            return None
        works = [item for item in lib.get("works") or [] if isinstance(item, dict)]
        if work_id:
            for work in works:
                if str(work.get("id") or "") == str(work_id):
                    return work
        key = os.path.normcase(str(path))
        for work in works:
            for candidate in library_mod.work_video_paths(work, existing_only=False):
                if os.path.normcase(str(candidate)) == key:
                    return work
        return None

    def _play_bookmark(self, bookmark: dict) -> None:
        """书签管理页「一键跳转」：打开对应视频的播放标签并跳到书签时间点。"""
        if not isinstance(bookmark, dict):
            return
        path_text = str(bookmark.get("video_path") or "").strip()
        if not path_text:
            self.console.write("跳转失败：这条书签没有记录视频路径。", "warn")
            return
        target = Path(path_text)
        try:
            exists = target.is_file()
        except OSError:
            exists = False
        if not exists:
            self.console.write(
                f"跳转失败：视频文件不存在：{target}；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        try:
            position = max(0, int(bookmark.get("position_ms") or 0))
        except (TypeError, ValueError):
            position = 0
        work = self._find_work_for_video(target, str(bookmark.get("work_id") or ""))
        if work is not None:
            self._open_playback_tab(work, target, start_ms=position)
            return
        fallback_meta = {
            "anime": str(bookmark.get("anime") or "").strip()
            or target.parent.name
            or target.stem,
            "season": str(bookmark.get("season") or "").strip() or "正片",
            "season_index": int(bookmark.get("season_index") or 0),
            "episode": str(bookmark.get("episode") or "").strip() or target.name,
            "work_id": str(bookmark.get("work_id") or "").strip(),
        }
        work = {
            "id": fallback_meta["work_id"],
            "title": str(bookmark.get("anime") or "").strip() or target.stem,
            "path": str(target.parent),
            "resources": [],
        }
        self._open_playback_tab(
            work, target, start_ms=position, meta=fallback_meta
        )

    def _on_bookmarks_changed(self) -> None:
        """任意入口（播放器 / 书签管理）改动书签后：刷新管理页与全部播放页的进度条刻度。"""
        view = getattr(self, "bookmark_view", None)
        if view is not None:
            view.reload_from_store()
        for player in list(getattr(self, "_players", {}).values()):
            try:
                player.refresh_bookmarks()
            except Exception:  # noqa: BLE001 - 刷新刻度失败不影响播放
                pass

    def _activate_player(self, player_id: str) -> None:
        view = self._players.get(player_id)
        if view is None:
            return
        panel = getattr(self, "detail_panel", None)
        if panel is not None:
            panel.snap_hide()
        self.stack.setCurrentWidget(view)
        self._active_player_id = player_id
        self.topbar.tabs.set_active(player_id)
        self.rail.select_key("")
        self.topbar.set_crumb("", "视频播放")
        self.run_panel.set_overview(view._tab_title or "视频播放")
        view.raise_()
        view.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_player_tab_activated(self, player_id: str) -> None:
        if player_id in self._players:
            self._activate_player(player_id)

    def _close_player_tab(
        self, player_id: str, *, return_to_tool: bool = True, fallback_id: str = ""
    ) -> None:
        view = self._players.get(player_id)
        if view is None:
            return
        # 关闭视频前先快照当前进度并立即落盘
        self._snapshot_view(view)
        self._players.pop(player_id, None)
        ids_before = self.topbar.tabs.tab_ids()
        try:
            index = ids_before.index(player_id)
        except ValueError:
            index = max(0, len(ids_before) - 1)
        was_active = self._active_player_id == player_id
        if self._fullscreen_player_id == player_id:
            self._exit_player_fullscreen()
        self.topbar.tabs.remove_tab(player_id)
        self.stack.removeWidget(view)
        try:
            view.shutdown()
        except Exception:  # noqa: BLE001 - 关页时别被播放器卡住
            pass
        view.deleteLater()
        self._flush_watch()
        self._refresh_watch_views()
        remaining = self.topbar.tabs.tab_ids()
        if was_active:
            target = ""
            if fallback_id and fallback_id in remaining:
                target = fallback_id
            elif remaining and return_to_tool:
                target = remaining[min(index, len(remaining) - 1)]
            if target:
                self._activate_player(target)
            else:
                self._active_player_id = ""
                self.topbar.tabs.set_active(None)
                if return_to_tool:
                    key = (
                        self._last_tool_key
                        if self._last_tool_key in self._tool_pages
                        else "rename"
                    )
                    self._on_tool(key)

    def _close_other_players(self, keep_id: str) -> None:
        if keep_id not in self._players:
            return
        for other in list(self.topbar.tabs.tab_ids()):
            if other != keep_id:
                self._close_player_tab(other, fallback_id=keep_id)

    def _on_player_state_changed(self, player_id: str, state: str) -> None:
        self.topbar.tabs.update_tab(player_id, state=state)
        if state in ("paused", "stopped", "ended", "error"):
            # 暂停 / 停止 / 播完 / 出错：立即快照并保存这个播放页的进度
            self._snapshot_view(self._players.get(player_id))
            self._flush_watch()
            self._refresh_watch_views()

    # ------------------------------------------------------------------ 观看记录 / 播放进度

    def _on_player_progress(self, path: str, position_ms: int, duration_ms: int) -> None:
        """播放中的进度只更新内存；落盘由暂停 / 关闭 / 退出 / 每 6 秒自动保存触发。"""
        self.watch.update_progress(path, position_ms, duration_ms)

    def _on_player_video_changed(self, player_id: str, path: str, label: str) -> None:
        view = self._players.get(player_id)
        if view is None:
            return
        work_id = str(getattr(view, "_work_id", "") or "")
        if not work_id:
            return
        title = str(getattr(view, "_work_title", "") or "").strip() or Path(path).stem
        self.watch.record_episode(work_id, title, path, label)
        self._flush_watch()
        self._refresh_watch_views()

    def _snapshot_view(self, view) -> None:
        """把某个播放页当前的实时位置写入观看记录内存（不落盘）。"""
        if view is None:
            return
        try:
            snapshot = view.current_progress()
        except Exception:  # noqa: BLE001 - 关窗时别被单个播放页卡住
            snapshot = None
        if snapshot is None:
            return
        path, position_ms, duration_ms = snapshot
        self.watch.update_progress(path, position_ms, duration_ms)

    def _snapshot_playing_players(self) -> None:
        """只快照正在播放的播放页（暂停页在暂停时已保存，避免旧位置覆盖新位置）。"""
        for view in list(self._players.values()):
            if getattr(view, "_play_state", "") == "playing":
                self._snapshot_view(view)

    def _snapshot_all_players(self) -> None:
        """关闭软件前快照所有播放页：先暂停页、后播放页，同一视频以正在播放的为准。"""
        views = list(self._players.values())
        views.sort(
            key=lambda v: 1 if getattr(v, "_play_state", "") == "playing" else 0
        )
        for view in views:
            self._snapshot_view(view)

    def _flush_watch(self, *, include_paused: bool = False) -> None:
        """快照当前播放页并立即把观看记录写入磁盘。"""
        if include_paused:
            self._snapshot_all_players()
        else:
            self._snapshot_playing_players()
        if self.watch.dirty:
            self.watch.flush()

    def _autosave_playback(self) -> None:
        """每 6 秒自动保存所有正在播放的视频进度。"""
        self._flush_watch()

    def _refresh_watch_views(self) -> None:
        stack = getattr(self, "stack", None)
        if stack is None:
            return
        current = stack.currentWidget()
        if current is self.warehouse_view:
            self.warehouse_view.refresh_history()
        elif current is self.library_view:
            self.library_view.refresh_playback()
        panel = getattr(self, "detail_panel", None)
        if panel is not None and panel.is_showing():
            panel.refresh_playback()

    def _on_watch_settings_changed(self) -> None:
        """设置页保存了观看历史开关 / 上限：立即刷新仓库历史条与各处进度显示。"""
        self.warehouse_view.refresh_history()
        refresh_library = getattr(self.library_view, "refresh_playback", None)
        if callable(refresh_library):
            refresh_library()
        panel = getattr(self, "detail_panel", None)
        if panel is not None and panel.is_showing():
            panel.refresh_playback()

    def _on_player_settings_changed(self) -> None:
        """设置页保存了超分辨率等播放器设置：让所有已打开的播放页立即应用。"""
        for view in self._players.values():
            view.apply_config()

    def _on_player_tab_title(self, player_id: str, title: str, tooltip: str) -> None:
        self.topbar.tabs.update_tab(player_id, title=title, tooltip=tooltip)
        if self._active_player_id == player_id:
            self.run_panel.set_overview(title or "视频播放")

    # ------------------------------------------------------------------ 全屏播放

    def _on_player_fullscreen_requested(self, player_id: str, active: bool) -> None:
        if active:
            if player_id not in self._players:
                return
            if self._active_player_id != player_id:
                self._activate_player(player_id)
            if self._fullscreen_player_id == player_id:
                return
            if self._fullscreen_player_id:
                self._exit_player_fullscreen()
            self._enter_player_fullscreen(player_id)
        else:
            if self._fullscreen_player_id == player_id:
                self._exit_player_fullscreen()
            else:
                view = self._players.get(player_id)
                if view is not None:
                    view.set_fullscreen_ui(False)

    def _enter_player_fullscreen(self, player_id: str) -> None:
        view = self._players.get(player_id)
        if view is None:
            return
        self._fullscreen_player_id = player_id
        self._was_maximized = self.isMaximized()
        self.topbar.hide()
        self.rail.hide()
        self.dock.hide()
        view.set_fullscreen_ui(True)
        self.showFullScreen()

    def _exit_player_fullscreen(self) -> None:
        player_id = self._fullscreen_player_id
        if not player_id:
            return
        self._fullscreen_player_id = ""
        view = self._players.get(player_id)
        if view is not None:
            view.set_fullscreen_ui(False)
        self.topbar.show()
        self.rail.show()
        self.dock.show()
        if self._was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        self._apply_dock_width(self._dock_width)

    def _exit_fullscreen_if_any(self) -> None:
        if self._fullscreen_player_id:
            self._exit_player_fullscreen()

    def _toggle_active_fullscreen(self) -> None:
        if self._fullscreen_player_id:
            self._exit_player_fullscreen()
            return
        view = self._players.get(self._active_player_id)
        if view is not None and self._active_player_id:
            view.set_fullscreen_ui(True)
            self._enter_player_fullscreen(self._active_player_id)

    def _search_warehouse_subtitles(self, work_id: str) -> None:
        """详情页「搜索字幕」：按 MKV剧集字幕检查 的分组与在线搜索流程补齐字幕。"""
        work = self.warehouse_view.work(work_id)
        if work is None:
            self.console.write(
                "搜索字幕失败：作品不在当前索引里；请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        title, videos = library_mod.subtitle_search_scope(work)
        if not videos:
            self.console.write(
                "这部作品下没有可补字幕的视频文件；如果文件刚被移动、改名或删除，"
                "请到「动漫管理」重新构建索引（构建本地 / AI）。",
                "warn",
            )
            return
        self.console.write(
            f"在线搜字幕：{title or '（未识别作品名）'}（{len(videos)} 个视频）", "cmd"
        )
        changed = False

        def on_changed() -> None:
            nonlocal changed
            changed = True

        open_dialog(self, title, videos, self.console, self.cfg, on_changed)
        if not changed:
            return
        self.console.write("字幕已写入视频目录，正在重扫这部作品并写回索引…", "info")
        updated = self.warehouse_view.refresh_work(work_id)
        if updated is not None:
            self.console.write(f"索引已刷新：{updated.get('title', '')}", "ok")
            if self.detail_panel.is_showing():
                self._on_warehouse_work_selected(work_id)

    def _switch_warehouse_season(self, work_id: str) -> None:
        """详情页季度切换：同步选中对应季度的卡片并把详情换成那一季。"""
        work = self.warehouse_view.work(work_id)
        if work is None:
            return
        self.warehouse_view.select_work(work_id)
        self.detail_panel.present(
            work, self.warehouse_view.index_path(), self.warehouse_view.library()
        )

    def _on_warehouse_work_selected(self, work_id: str) -> None:
        work = self.warehouse_view.work(work_id)
        if work is None:
            return
        self.detail_panel.present(
            work, self.warehouse_view.index_path(), self.warehouse_view.library()
        )

    def _on_warehouse_metadata_changed(self, work_id: str) -> None:
        if not self.detail_panel.is_showing() or self.detail_panel.work_id != work_id:
            return
        work = self.warehouse_view.work(work_id)
        if work is None:
            return
        self.detail_panel.present(
            work, self.warehouse_view.index_path(), self.warehouse_view.library()
        )

    # ------------------------------------------------------------------ 命令

    def _on_command(self, text: str) -> None:
        try:
            argv = [a.strip('"').strip("'") for a in shlex.split(text, posix=False)]
        except ValueError as exc:
            self.console.write(f"命令解析失败：{exc}", "error")
            return
        if not argv:
            return
        if argv[0].lower() in {"minxi", "minxi.exe"}:
            argv = argv[1:]

        self.console.echo(argv)
        try:
            code = run_command(argv, self.console.write)
        except SystemExit:
            return
        except Exception as exc:  # 终端里不该因为异常就崩掉
            self.console.write(f"{type(exc).__name__}: {exc}", "error")
            return
        if code:
            self.console.write(f"[退出码 {code}]", "warn")

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        # 停留在设置页直接关窗时，也把未保存的改动自动保存
        if self.stack.currentWidget() is self.settings_view:
            self.settings_view.autosave_on_leave()
        sizes = self.dock_split.sizes()
        if sizes:
            self.cfg.console_height = max(80, sizes[0])
        dock_sizes = self.body_split.sizes()
        if len(dock_sizes) >= 2:
            self.cfg.dock_width = max(self.DOCK_MIN, int(dock_sizes[1]))
        self.cfg.ui_mode = self._mode
        try:
            self.anime_view.shutdown()
        except Exception:  # noqa: BLE001 - 退出时别因为下载线程卡住关窗
            pass
        self._watch_timer.stop()
        # 关闭软件前：先快照所有视频页进度（含暂停页）并落盘，再让各播放页收尾
        self._flush_watch(include_paused=True)
        for player in list(self._players.values()):
            try:
                player.shutdown()
            except Exception:  # noqa: BLE001 - 退出时别被播放器卡住关窗
                pass
        self._watch_timer.stop()
        try:
            # 播放页收尾时可能又发了最后一帧进度，这里只补一次写入
            if self.watch.dirty:
                self.watch.flush()
        except Exception:  # noqa: BLE001 - 记进度失败不拦着退出
            pass
        try:
            self.cfg.save()
        except OSError:
            pass
        super().closeEvent(event)


def run_gui(argv: list[str] | None = None) -> int:
    try:
        cfg = config_mod.Config.load()
    except Exception:  # noqa: BLE001 - 配置坏了也要能打开界面
        cfg = None
    mode = getattr(cfg, "ui_mode", "dark") if cfg is not None else "dark"
    scale = config_mod.normalize_ui_scale(
        getattr(cfg, "ui_scale", config_mod.UI_SCALE_DEFAULT)
        if cfg is not None
        else config_mod.UI_SCALE_DEFAULT
    )
    # 整界面等比缩放必须在 QApplication 创建之前设好；默认 100% 时不动它
    if scale != config_mod.UI_SCALE_DEFAULT:
        os.environ["QT_SCALE_FACTOR"] = config_mod.ui_scale_factor(scale)
    # 125% / 175% 这类分数缩放不取整，保持与所选档位一致
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    QApplication.setApplicationName("mx_anime_tool")
    qapp = QApplication(sys.argv[:1])
    theme.apply_theme(qapp, mode)
    window = MainWindow()
    window.show()
    return qapp.exec()
