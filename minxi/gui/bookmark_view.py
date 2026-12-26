"""书签管理工作台：以竖向票根卡片瀑布流展示书签（最新添加在最前，可切新→旧 / 旧→新）。

页面只负责呈现与交互，书签 / 标签 / 分组规则都在 ``core.bookmarks``；
播放器通过主窗口共用同一个 ``BookmarkStore``，任何一处改动都会同步刷新。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core import bookmarks as bm_mod
from ..core import config as config_mod
from . import theme
from .bookmark_dialog import (
    BookmarkEditDialog,
    GroupManagerDialog,
    TagPaletteDialog,
)
from .console import ConsoleWidget
from .bookmark_cards import BookmarkCard, BookmarkRow, BookmarkWaterfall
from .widgets import set_variant


class BookmarkView(QWidget):
    """「书签管理」页：竖向票根卡瀑布流，按添加时间排序（左上角可切换新→旧 / 旧→新）。"""

    bookmarks_changed = Signal()
    # 主窗口收到后打开 / 切换到对应播放页并跳到书签时间点
    play_requested = Signal(object)

    def __init__(
        self,
        console: ConsoleWidget,
        cfg: config_mod.Config,
        parent: QWidget | None = None,
        *,
        bookmarks: bm_mod.BookmarkStore | None = None,
        catalog_provider=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.console = console
        self.cfg = cfg
        self.store = bookmarks if bookmarks is not None else bm_mod.BookmarkStore(cfg=cfg)
        self._catalog_provider = catalog_provider
        self._selected_id = 0
        self._query = ""
        self._tag_filter = ""
        self._group_filter = ""
        self._sort = "oldest" if getattr(cfg, "bookmark_sort", "") == "oldest" else "newest"
        self._items: list[dict] = []
        self.rows: dict[int, BookmarkCard] = {}
        self._updating_filter = False

        root = QVBoxLayout(self)
        # 与其他工作台页面一致：四周留出 22 / 20 / 22 / 18 的页边距
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)
        # ---- 搜索 / 标签 / 分组筛选 ----
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("搜索 ID / 动漫 / 季 / 集数 / 标签 / 分组 / 备注 / 时间点…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setToolTip("输入关键词即时筛选（书签 ID、动漫名、季、集数、标签、分组、备注、时间点）")
        self.search_edit.textChanged.connect(self._on_query_changed)
        toolbar.addWidget(self.search_edit, 1)

        self.tag_filter = QComboBox(self)
        self.tag_filter.setMinimumWidth(126)
        self.tag_filter.setMaximumWidth(170)
        self.tag_filter.setToolTip("按标签筛选书签")
        self.tag_filter.currentIndexChanged.connect(self._on_tag_filter_changed)
        toolbar.addWidget(self.tag_filter, 0)

        self.group_filter = QComboBox(self)
        self.group_filter.setMinimumWidth(126)
        self.group_filter.setMaximumWidth(170)
        self.group_filter.setToolTip("按书签分组筛选")
        self.group_filter.currentIndexChanged.connect(self._on_group_filter_changed)
        toolbar.addWidget(self.group_filter, 0)
        root.addLayout(toolbar)

        # ---- 排序（列表左上角） / 统计 / 操作 ----
        second = QHBoxLayout()
        second.setSpacing(8)
        sort_cap = QLabel("按添加时间", self)
        sort_cap.setObjectName("bmSortCap")
        sort_cap.setToolTip("书签按添加时间排序：最新添加的排在最上面")
        second.addWidget(sort_cap, 0)

        self.sort_toggle_btn = self._sort_button("", "点击切换排序：新到旧 / 旧到新")
        self.sort_toggle_btn.clicked.connect(self._toggle_sort)
        self._sync_sort_button()
        second.addWidget(self.sort_toggle_btn, 0)
        second.addSpacing(4)

        self.stats_label = QLabel("", self)
        self.stats_label.setProperty("role", "hint")
        self.stats_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.stats_label.setMinimumWidth(60)
        second.addWidget(self.stats_label, 1)

        self.groups_btn = QPushButton("分组管理", self)
        self.groups_btn.setToolTip("创建 / 重命名 / 删除书签分组")
        self.groups_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.groups_btn.setProperty("compactToolbar", True)
        set_variant(self.groups_btn, "ghost")
        self.groups_btn.clicked.connect(self.open_group_dialog)
        second.addWidget(self.groups_btn, 0)

        self.palette_btn = QPushButton("标签管理", self)
        self.palette_btn.setToolTip("新建标签、修改标签颜色，管理自定义标签与标签分组")
        self.palette_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.palette_btn.setProperty("compactToolbar", True)
        self.palette_btn.clicked.connect(self.open_palette_dialog)
        set_variant(self.palette_btn, "ghost")
        second.addWidget(self.palette_btn, 0)

        self.edit_btn = QPushButton("编辑", self)
        self.edit_btn.setToolTip("编辑选中的书签（标签、主标签、分组、备注、时间点）")
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.setProperty("compactToolbar", True)
        self.edit_btn.clicked.connect(lambda: self.edit_selected())
        second.addWidget(self.edit_btn, 0)

        self.delete_btn = QPushButton("删除", self)
        self.delete_btn.setToolTip("删除选中的书签")
        self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_btn.setProperty("compactToolbar", True)
        set_variant(self.delete_btn, "danger")
        self.delete_btn.clicked.connect(lambda: self.delete_selected())
        second.addWidget(self.delete_btn, 0)

        self.jump_btn = QPushButton("跳转播放", self)
        self.jump_btn.setToolTip("打开对应视频并跳到书签时间点播放")
        self.jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_btn.setProperty("compactToolbar", True)
        self.jump_btn.clicked.connect(lambda: self.jump_selected())
        second.addWidget(self.jump_btn, 0)
        root.addLayout(second)

        # ---- 竖向瀑布流 ----
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.viewport().setAutoFillBackground(False)
        self.list_host = QWidget()
        self.list_host.setObjectName("bmListHost")
        self.list_host.installEventFilter(self)
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(10)
        self.waterfall = BookmarkWaterfall(self.list_host)
        self.waterfall.background_clicked.connect(self._clear_selection)
        self.list_layout.addWidget(self.waterfall, 0)
        self.empty_label = QLabel(self.list_host)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setProperty("role", "hint")
        self.empty_label.setMinimumHeight(160)
        self.empty_label.setVisible(False)
        self.list_layout.addWidget(self.empty_label)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(self.list_host)
        root.addWidget(self.scroll, 1)

        self._apply_local_style()
        self.reload()

    def _sort_button(self, text: str, tip: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName("bmSortBtn")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(tip)
        return button

    @staticmethod
    def _sort_text(mode: str) -> str:
        return "↑ 旧到新" if mode == "oldest" else "↓ 新到旧"

    def _sync_sort_button(self) -> None:
        newest = self._sort != "oldest"
        self.sort_toggle_btn.setText(self._sort_text(self._sort))
        self.sort_toggle_btn.setToolTip(
            "当前：新到旧（最新添加的在最上面），点击切换为旧到新"
            if newest
            else "当前：旧到新（最早添加的在最上面），点击切换为新到旧"
        )

    def _toggle_sort(self) -> None:
        self.set_sort("oldest" if self._sort == "newest" else "newest")

    # ------------------------------------------------------------------ 样式 / 主题

    def _apply_local_style(self) -> None:
        teal = theme.qc("TEAL")
        on_bg = f"rgba({teal.red()}, {teal.green()}, {teal.blue()}, 0.16)"
        self.setStyleSheet(
            f"""
QLabel#bmSortCap {{
    font-size: 11.5px; font-weight: 700; color: {theme.qc("MUTED_INK").name()};
}}
QPushButton#bmSortBtn {{
    min-height: 28px; max-height: 28px; padding: 0 11px;
    border-radius: 8px; font-size: 12px; font-weight: 700;
    background: {on_bg};
    border: 1px solid {theme.qc("FILTER_ON_BORDER").name()};
    color: {theme.qc("FILTER_ON_TEXT").name()};
}}
QPushButton#bmSortBtn:hover {{
    border-color: {theme.qc("TEAL").name()};
}}
QPushButton#bmSortBtn:pressed {{
    background: {theme.qc("RAISED").name()};
}}
QPushButton[compactToolbar="true"] {{
    min-height: 30px; max-height: 30px; padding: 0 11px; font-size: 11.5px;
}}
"""
        )

    def refresh_theme(self) -> None:
        self._apply_local_style()
        self.reload()

    # ------------------------------------------------------------------ 刷新 / 数据

    def reload(self) -> None:
        """从 BookmarkStore 重新读取并重建分组列表（保持当前搜索 / 筛选 / 选中）。"""
        self._refresh_tag_filter()
        self._refresh_group_filter()
        self._items = self._collect_items()
        if self._selected_id and self.store.get_bookmark(self._selected_id) is None:
            self._selected_id = 0
        self._rebuild_list()
        self._update_stats()
        self._sync_actions()

    def reload_from_store(self) -> None:
        """主窗口在播放器 / 其它入口改动书签后调用：只刷新不广播。"""
        self.reload()

    def _refresh_tag_filter(self) -> None:
        counts = self.store.tag_counts()
        current = self._tag_filter
        self._updating_filter = True
        try:
            self.tag_filter.clear()
            self.tag_filter.addItem("全部标签", "")
            total = sum(counts.values())
            self.tag_filter.setItemData(
                0, f"全部 {total} 次使用", Qt.ItemDataRole.ToolTipRole
            )
            for tag in self.store.all_tags():
                name = str(tag["name"])
                count = counts.get(name, 0)
                if not count:
                    continue
                self.tag_filter.addItem(f"{name}（{count}）", name)
                index = self.tag_filter.count() - 1
                self.tag_filter.setItemData(
                    index,
                    f"{name} · {tag['color']}",
                    Qt.ItemDataRole.ToolTipRole,
                )
            # 当前筛选标签已无书签时回落全部
            if current and current not in counts:
                current = ""
                self._tag_filter = ""
            index = self.tag_filter.findData(current)
            self.tag_filter.setCurrentIndex(max(0, index))
        finally:
            self._updating_filter = False

    def _refresh_group_filter(self) -> None:
        groups = self.store.groups()
        stats = self.store.stats()
        ungrouped = int(stats.get("ungrouped") or 0)
        current = self._group_filter
        valid = {str(group["name"]) for group in groups}
        if ungrouped:
            valid.add(bm_mod.UNGROUPED_GROUP)
        self._updating_filter = True
        try:
            self.group_filter.clear()
            self.group_filter.addItem("全部分组", "")
            self.group_filter.setItemData(
                0,
                f"全部分组 · 共 {stats['bookmarks']} 个书签",
                Qt.ItemDataRole.ToolTipRole,
            )
            for group in groups:
                name = str(group["name"])
                self.group_filter.addItem(f"{name}（{group['count']}）", name)
                self.group_filter.setItemData(
                    self.group_filter.count() - 1,
                    f"书签分组「{name}」· {group['count']} 个书签",
                    Qt.ItemDataRole.ToolTipRole,
                )
            if ungrouped:
                self.group_filter.addItem(
                    f"{bm_mod.UNGROUPED_GROUP}（{ungrouped}）", bm_mod.UNGROUPED_GROUP
                )
            if current and current not in valid:
                current = ""
                self._group_filter = ""
            index = self.group_filter.findData(current) if current else 0
            self.group_filter.setCurrentIndex(max(0, index))
        finally:
            self._updating_filter = False

    def _collect_items(self) -> list[dict]:
        """把所有匹配筛选条件的书签摊平，并按添加时间排序（新→旧 / 旧→新）。"""
        items: list[dict] = []
        for group in self.store.grouped(
            query=self._query, tag=self._tag_filter, group=self._group_filter
        ):
            for season in group.get("seasons") or []:
                for bookmark in season.get("bookmarks") or []:
                    items.append(bookmark)
        reverse = self._sort != "oldest"
        items.sort(
            key=lambda item: (
                float(item.get("created_at") or 0.0),
                int(item.get("id") or 0),
            ),
            reverse=reverse,
        )
        return items

    def _rebuild_list(self) -> None:
        for row in self.rows.values():
            row.setParent(None)
            row.deleteLater()
        self.rows = {}

        if not self._items:
            self.waterfall.set_cards([])
            self.empty_label.setText(self._empty_text())
            self.empty_label.setVisible(True)
            return

        self.empty_label.setVisible(False)
        cards: list[BookmarkCard] = []
        for bookmark in self._items:
            row = BookmarkCard(bookmark, self.waterfall, show_anime=True, show_group=True)
            self._register_row(row)
            cards.append(row)
        self.waterfall.set_cards(cards)

    def _empty_text(self) -> str:
        stats = self.store.stats()
        if self._query or self._tag_filter or self._group_filter:
            return "没有匹配的书签：换个关键词或清除标签 / 分组筛选试试。"
        if stats["bookmarks"] == 0:
            return "还没有书签。打开视频后在播放器里按 T（或点底部「书签」按钮）添加。"
        return "暂无书签。"

    def _register_row(self, row: BookmarkRow) -> None:
        row.clicked.connect(self._on_row_clicked)
        row.double_clicked.connect(self.jump_to)
        row.edit_requested.connect(self.edit_bookmark)
        row.delete_requested.connect(self.delete_bookmark)
        row.jump_requested.connect(self.jump_to)
        row.set_selected(row.bookmark_id == self._selected_id)
        self.rows[row.bookmark_id] = row

    def _update_stats(self) -> None:
        stats = self.store.stats()
        matched = len(self._items)
        suffix = f"{stats['groups']} 个分组"
        if self._query or self._tag_filter or self._group_filter:
            text = (
                f"匹配 {matched} / 共 {stats['bookmarks']} 个书签 · "
                f"{stats['anime']} 部动漫 · {stats['seasons']} 季 · {suffix}"
            )
        else:
            text = (
                f"共 {stats['bookmarks']} 个书签 · {stats['anime']} 部动漫 · "
                f"{stats['seasons']} 季 · {suffix}"
            )
        self.stats_label.setText(text)

    # ------------------------------------------------------------------ 筛选 / 视图

    def _on_query_changed(self, text: str) -> None:
        self._query = text.strip()
        self.reload()

    def _on_tag_filter_changed(self, _index: int) -> None:
        if self._updating_filter:
            return
        self._tag_filter = str(self.tag_filter.currentData() or "")
        self.reload()

    def _on_group_filter_changed(self, _index: int) -> None:
        if self._updating_filter:
            return
        self._group_filter = str(self.group_filter.currentData() or "")
        self.reload()

    def set_sort(self, mode: str) -> None:
        """切换排序：newest（新→旧，默认）/ oldest（旧→新）。配置随主窗口关闭时统一保存。"""
        mode = "oldest" if mode == "oldest" else "newest"
        changed = mode != self._sort
        self._sort = mode
        self._sync_sort_button()
        try:
            self.cfg.bookmark_sort = mode
        except AttributeError:
            pass
        if changed:
            try:
                self.scroll.verticalScrollBar().setValue(0)
            except AttributeError:
                pass
            self.reload()


    def _clear_selection(self) -> None:
        if self._selected_id:
            self.select(0)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._clear_selection()
        super().mousePressEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.list_host
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._clear_selection()
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------ 选中

    def _on_row_clicked(self, bookmark_id: int) -> None:
        self.select(bookmark_id)

    def select(self, bookmark_id: int) -> None:
        self._selected_id = int(bookmark_id or 0)
        for key, row in self.rows.items():
            row.set_selected(key == self._selected_id)
        self._sync_actions()

    def _sync_actions(self) -> None:
        has = bool(self._selected_id) and self.store.get_bookmark(self._selected_id) is not None
        self.edit_btn.setEnabled(has)
        self.delete_btn.setEnabled(has)
        self.jump_btn.setEnabled(has)

    def selected_bookmark(self) -> dict | None:
        if not self._selected_id:
            return None
        entry = self.store.get_bookmark(self._selected_id)
        return self.store.decorate(entry) if entry is not None else None

    # ------------------------------------------------------------------ 视频目录

    def _catalog(self) -> list[dict]:
        entries: list[dict] = []
        seen: set[str] = set()
        if callable(self._catalog_provider):
            try:
                raw_items = self._catalog_provider() or []
            except Exception:  # noqa: BLE001 - 目录读取失败不阻塞书签管理
                raw_items = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "").strip()
                if not path:
                    continue
                key = bm_mod.video_key(path)
                if key in seen:
                    continue
                seen.add(key)
                entries.append(dict(item))
        # 已有书签里的视频也补进目录，保证没打开过作品索引时仍能编辑
        for bookmark in self.store.bookmarks():
            path = str(bookmark.get("video_path") or "").strip()
            if not path:
                continue
            key = bm_mod.video_key(path)
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "path": path,
                    "anime": bookmark.get("anime") or "",
                    "season": bookmark.get("season") or "",
                    "season_index": bookmark.get("season_index") or 0,
                    "episode": bookmark.get("episode") or "",
                    "work_id": bookmark.get("work_id") or "",
                    "name": "",
                }
            )
        return entries

    # ------------------------------------------------------------------ 编辑 / 删除 / 跳转

    def edit_selected(self) -> None:
        if self._selected_id:
            self.edit_bookmark(self._selected_id)

    def edit_bookmark(self, bookmark_id: int) -> None:
        bookmark_id = int(bookmark_id or 0)
        entry = self.store.get_bookmark(bookmark_id)
        if entry is None:
            return
        decorated = self.store.decorate(entry)
        catalog = self._catalog()
        dialog = BookmarkEditDialog(
            self.store, self, bookmark=decorated, catalog=catalog
        )
        if dialog.exec() != BookmarkEditDialog.DialogCode.Accepted:
            return
        result = dialog.result_bookmark or {}
        group_name = str(result.get("group") or "")
        self.console.write(
            f"已更新书签：{result.get('episode') or '视频'} · {result.get('clock_text') or ''}"
            f" · {' / '.join(result.get('tags') or [])}"
            + (f" · 分组：{group_name}" if group_name else ""),
            "ok",
        )
        self.reload()
        self.select(bookmark_id)
        self.bookmarks_changed.emit()

    def delete_selected(self) -> None:
        if self._selected_id:
            self.delete_bookmark(self._selected_id)

    def delete_bookmark(self, bookmark_id: int, *, confirm: bool = True) -> bool:
        bookmark_id = int(bookmark_id or 0)
        entry = self.store.get_bookmark(bookmark_id)
        if entry is None:
            return False
        decorated = self.store.decorate(entry)
        if confirm:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("删除书签")
            box.setText(
                f"删除这条书签？\n《{decorated.get('anime') or '未分类动漫'}》"
                f" {decorated.get('episode') or ''} · {decorated.get('clock_text') or ''}\n"
                f"标签：{' / '.join(decorated.get('tags') or []) or '无'}"
            )
            delete_btn = box.addButton("删除", QMessageBox.ButtonRole.DestructiveRole)
            cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()
            if box.clickedButton() is not delete_btn:
                return False
        removed = self.store.delete_bookmark(bookmark_id)
        if not removed:
            return False
        if self._selected_id == bookmark_id:
            self._selected_id = 0
        self.console.write(
            f"已删除书签：{decorated.get('episode') or '视频'} · {decorated.get('clock_text') or ''}",
            "ok",
        )
        self.reload()
        self.bookmarks_changed.emit()
        return True

    def jump_selected(self) -> None:
        if self._selected_id:
            self.jump_to(self._selected_id)

    def jump_to(self, bookmark_id: int) -> bool:
        bookmark_id = int(bookmark_id or 0)
        entry = self.store.get_bookmark(bookmark_id)
        if entry is None:
            return False
        self.select(bookmark_id)
        decorated = self.store.decorate(entry)
        self.console.write(
            f"跳转播放：{decorated.get('anime') or ''} {decorated.get('episode') or ''}"
            f" · {decorated.get('clock_text') or ''}（{decorated.get('video_path')}）",
            "info",
        )
        self.play_requested.emit(decorated)
        return True

    # ------------------------------------------------------------------ 分组 / 标签管理

    def open_group_dialog(self) -> None:
        dialog = GroupManagerDialog(self.store, self)
        changed = {"flag": False}

        def on_changed() -> None:
            changed["flag"] = True
            self.reload()

        dialog.changed.connect(on_changed)
        dialog.exec()
        self.reload()
        if changed["flag"]:
            self.bookmarks_changed.emit()

    def open_palette_dialog(self) -> None:
        dialog = TagPaletteDialog(self.store, self)
        dialog.changed.connect(self._on_palette_changed)
        dialog.exec()
        self.reload()
        self.bookmarks_changed.emit()

    def _on_palette_changed(self) -> None:
        self.reload()
        self.bookmarks_changed.emit()
