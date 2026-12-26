"""MKV 剧集字幕检查工作台：选目录 → 扫描 → 看表格 / 导出 CSV。

界面上只有一条主线：**一个目录进，一张表出**。表格是两层树：作品是父节点，
每一集挂在它下面。父节点左侧的三角可以收起整部作品——查字幕时最常做的事
就是「这部番到底缺哪几集」，收起后一屏能装下十几部，缺得多的直接浮出来。

「仅显示缺字幕 / 仅显示有字幕」是纯前端筛选：扫描结果拿到后不再重扫，
按下只换一种呈现——缺的那几集挑出来补，或者把补好的挑出来核对。再按一下取消。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import config as config_mod
from ..core import fs, subcheck, subsearch
from . import theme
from .console import ConsoleWidget
from .subsearch_dialog import open_dialog
from .task import Task
from .widgets import set_variant

COLUMNS = ("集号", "视频文件", "内嵌字幕", "外挂字幕", "结论")
# 第一列要留出折叠三角的位置，比纯文字宽度多给 20px
WIDTHS = (106, None, 150, 190, 96)  # None = 拉伸
ROW_HEIGHT = 30
GROUP_HEIGHT = 34

# 表头点击后的排序说明：结论列最有用的就是「问题在前」
HEADER_TIPS = (
    "点一下按集号排（同组内 01、02…）",
    "点一下按文件名排（自然序，02 在 10 前面）",
    "点一下把有内嵌字幕的排前面，再点反转",
    "点一下把有外挂字幕的排前面，再点反转",
    "点一下把「无字幕」「读取失败」排最前，再点反转",
)


class SubcheckView(QWidget):
    """「MKV剧集字幕检查」页。所有判定都在 core.subcheck 里，这里只管呈现。"""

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
        self._report: subcheck.CheckReport | None = None
        self._tasks: list[Task] = []
        self._busy = False
        # 排序状态：默认按集号正序（也就是「分门别类」的原始顺序）。
        # 不用视图自带的排序——作品是父节点，交给它排会把组头和集数混在一起。
        self._sort_column = 0
        self._sort_desc = False

        # --- 目录 ---
        self.dir_edit = QLineEdit(self)
        self.dir_edit.setPlaceholderText("视频所在目录（只扫描 .mkv）")
        self.dir_edit.setText(cfg.subcheck_dir)
        self.dir_edit.setCursorPosition(0)
        self.dir_edit.setClearButtonEnabled(True)

        dir_browse = QPushButton("浏览…", self)
        dir_browse.clicked.connect(self._browse)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("视频目录", self), 0, 0)
        grid.addWidget(self.dir_edit, 0, 1)
        grid.addWidget(dir_browse, 0, 2)
        grid.setColumnStretch(1, 1)

        # --- 动作条 ---
        self.recursive = QCheckBox("含子目录", self)
        self.recursive.setChecked(cfg.subcheck_recursive)

        self.embedded = QCheckBox("查内嵌", self)
        self.embedded.setChecked(cfg.subcheck_embedded)
        self.embedded.setToolTip("解析 MKV 容器里的字幕轨（纯标准库读 EBML，不依赖 ffmpeg）")

        self.external = QCheckBox("查外挂", self)
        self.external.setChecked(cfg.subcheck_external)
        self.external.setToolTip("查找视频旁边同名的 .ass / .srt / .vtt 等字幕，含 Subs 子目录")

        self.scan_btn = QPushButton("开始检查", self)
        self.scan_btn.setDefault(True)
        self.scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_btn.clicked.connect(self.scan_all)
        set_variant(self.scan_btn, "primary")

        # 两个筛选按钮是互斥的：按下去只留那一半，再按一下取消（看全部）。
        # 扫描结果已经在手上了，这里只是换个看法，不会重扫。
        self.filter_missing_btn = QPushButton("仅显示缺字幕", self)
        self.filter_missing_btn.setToolTip(
            "只留没有字幕的集（无字幕 / 疑似外挂 / 读取失败）；再点一下看全部"
        )
        self.filter_missing_btn.setCheckable(True)
        self.filter_missing_btn.clicked.connect(
            lambda: self._on_filter_clicked(subcheck.FILTER_MISSING)
        )

        self.filter_has_btn = QPushButton("仅显示有字幕", self)
        self.filter_has_btn.setToolTip(
            "只留有字幕的集（内嵌或外挂都算）；再点一下看全部"
        )
        self.filter_has_btn.setCheckable(True)
        self.filter_has_btn.clicked.connect(
            lambda: self._on_filter_clicked(subcheck.FILTER_HAS)
        )

        for button in (self.filter_missing_btn, self.filter_has_btn):
            # 按下态用主题的强调色（和左侧工具条的选中项一致），白天 / 黑夜下都看得清
            set_variant(button, "filter")

        # 折叠/展开全部：作品多的时候，收起后一屏能横向对比每部番缺多少集
        self.collapse_btn = QPushButton("全部折叠", self)
        self.collapse_btn.setToolTip("收起所有作品，只看每部番的集数与缺集数")
        self.collapse_btn.setEnabled(False)
        self.collapse_btn.clicked.connect(self._toggle_collapse_all)

        self.search_btn = QPushButton("在线搜字幕", self)
        self.search_btn.setToolTip(
            "按选中作品名去伪射手 / 动漫花园找字幕；缺的集会按集号配到视频旁边"
        )
        self.search_btn.setEnabled(False)
        self.search_btn.clicked.connect(self.search_online)

        self.csv_btn = QPushButton("导出 CSV", self)
        self.csv_btn.setEnabled(False)
        self.csv_btn.clicked.connect(self.export_csv)

        self.open_selected_btn = QPushButton("打开选中视频所在目录", self)
        self.open_selected_btn.setToolTip("打开选中这一集所在的文件夹（双击表格行也行）")
        self.open_selected_btn.setEnabled(False)
        self.open_selected_btn.clicked.connect(self.open_selected)

        self.open_btn = QPushButton("打开根目录", self)
        self.open_btn.setToolTip("打开上面填写的视频目录本身")
        self.open_btn.clicked.connect(self.open_root)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(self.recursive)
        bar.addWidget(self.embedded)
        bar.addWidget(self.external)
        bar.addSpacing(6)
        bar.addWidget(self.scan_btn)
        bar.addStretch(1)

        # 第二行是「怎么看结果」：筛选 + 折叠 + 打开 + 导出
        view_bar = QHBoxLayout()
        view_bar.setSpacing(8)
        view_bar.addWidget(self.filter_missing_btn)
        view_bar.addWidget(self.filter_has_btn)
        view_bar.addWidget(self.collapse_btn)
        view_bar.addStretch(1)
        view_bar.addWidget(self.search_btn)
        view_bar.addWidget(self.open_selected_btn)
        view_bar.addWidget(self.csv_btn)
        view_bar.addWidget(self.open_btn)

        self.hint = QLabel(
            "点表头排序，点左侧三角折叠作品；选中一行或整部作品可在线搜字幕补缺。",
            self,
        )
        self.hint.setProperty("role", "hint")
        self.hint.setWordWrap(True)

        # --- 结果树 ---
        # 用树而不是表格：作品是父节点，原生折叠箭头就长在左侧，
        # 收起后组内集数不占地方，一眼扫完整个季度。
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("plan")
        self.tree.setColumnCount(len(COLUMNS))
        self.tree.setHeaderLabels(list(COLUMNS))
        self.tree.setFrameShape(QFrame.NoFrame)
        self.tree.setAlternatingRowColors(True)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setRootIsDecorated(True)
        # 只缩进一级，缩进太多会把「集号」列挤到看不出是第几集
        self.tree.setIndentation(14)
        self.tree.setAllColumnsShowFocus(True)
        # 单行显示：BDRip 的文件名很长，折行会被固定行高切掉，省略号 + tooltip 更好读
        self.tree.setWordWrap(False)
        self.tree.setTextElideMode(Qt.ElideRight)
        self.tree.setSortingEnabled(False)  # 排序自己做，见 _on_header_clicked
        self.tree.setUniformRowHeights(True)
        self.tree.itemDoubleClicked.connect(self._open_item)
        self.tree.itemSelectionChanged.connect(self._update_open_selected)
        self.tree.itemExpanded.connect(self._sync_collapse_btn)
        self.tree.itemCollapsed.connect(self._sync_collapse_btn)

        header = self.tree.header()
        for index, width in enumerate(WIDTHS):
            if width is None:
                header.setSectionResizeMode(index, QHeaderView.Stretch)
            else:
                header.setSectionResizeMode(index, QHeaderView.Interactive)
                self.tree.setColumnWidth(index, width)
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)  # 用文字箭头，见 _sync_sort_indicator
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.sectionClicked.connect(self._on_header_clicked)
        for index, tip in enumerate(HEADER_TIPS):
            self.tree.headerItem().setToolTip(index, tip)
        self._sync_sort_indicator()

        self.summary = QLabel("尚未检查", self)
        self.summary.setProperty("role", "hint")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(8)
        layout.addLayout(grid)
        layout.addLayout(bar)
        layout.addLayout(view_bar)
        layout.addWidget(self.hint)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.summary)

    # ------------------------------------------------------------------ 目录

    def _browse(self) -> None:
        current = self.dir_edit.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择视频目录", start)
        if chosen:
            self.dir_edit.setText(chosen)

    # ------------------------------------------------------------------ 命令

    def _argv(self) -> list[str]:
        argv = ["subcheck", "scan", self.dir_edit.text().strip()]
        if self.recursive.isChecked():
            argv.append("-r")
        if not self.embedded.isChecked():
            argv.append("--no-embedded")
        if not self.external.isChecked():
            argv.append("--no-external")
        return argv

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
        self.console.write(f"检查失败：{message}", "error")
        self.summary.setText("检查失败，详情见下方终端")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.scan_btn, self.recursive, self.embedded,
            self.external, self.filter_missing_btn, self.filter_has_btn,
            self.open_btn,
        ):
            widget.setEnabled(not busy)
        self.csv_btn.setEnabled(not busy and bool(self._report and self._report.total))
        self._sync_collapse_btn()
        self._update_open_selected()

    # ------------------------------------------------------------------ 扫描

    def scan_all(self) -> None:
        if self._busy:
            return
        folder = self.dir_edit.text().strip()
        if not folder:
            self.console.write("请先选择视频目录。", "error")
            self.summary.setText("还没选目录")
            return
        if not self.embedded.isChecked() and not self.external.isChecked():
            self.console.write("「查内嵌」和「查外挂」至少要开一个。", "error")
            return

        self.console.echo(self._argv())
        self._report = None
        self._set_busy(True)
        self.csv_btn.setEnabled(False)
        self.tree.clear()
        self._sync_collapse_btn()
        self.summary.setText("正在读取容器轨道与同名字幕…")

        recursive = self.recursive.isChecked()
        check_embedded = self.embedded.isChecked()
        check_external = self.external.isChecked()

        def work() -> subcheck.CheckReport:
            return subcheck.scan(
                folder,
                recursive=recursive,
                check_embedded=check_embedded,
                check_external=check_external,
            )

        self._start_task(work, self._on_scanned)

    def _on_scanned(self, report: subcheck.CheckReport) -> None:
        self._set_busy(False)
        self._report = report

        if report.missing_root:
            self.console.write(f"目录不存在：{report.root}", "error")
            self.summary.setText("目录不存在")
            return
        if not report.total:
            self.console.write("目录里没有 .mkv 文件。", "error")
            if not self.recursive.isChecked():
                self.console.write("提示：视频可能在子目录里，勾选「含子目录」后重试。", "warn")
            self.summary.setText("没有找到 MKV 文件")
            return

        self._fill_table()
        self._remember()
        self.csv_btn.setEnabled(True)

        self.console.write(report.summary(), "ok" if not report.without_subtitle else "warn")
        for entry in report.without_subtitle[:5]:
            self.console.write(
                f"  无字幕：{entry.episode_label} {entry.video.name}", "warn"
            )
        if len(report.without_subtitle) > 5:
            self.console.write(f"  ... 其余 {len(report.without_subtitle) - 5} 集见上表", "info")
        for entry in report.entries:
            if entry.info is not None and entry.info.error:
                self.console.write(f"{entry.video.name}：{entry.info.error}", "error")

        self.summary.setText(report.summary())

    # ------------------------------------------------------------------ 导出

    def export_csv(self) -> None:
        report = self._report
        if report is None or not report.total:
            self.console.write("还没有可导出的检查结果。", "warn")
            return

        default = Path(report.root) / f"字幕检查_{Path(report.root).name or '结果'}.csv"
        chosen, _filter = QFileDialog.getSaveFileName(
            self, "导出 CSV", str(default), "CSV 文件 (*.csv)"
        )
        if not chosen:
            return

        argv = self._argv() + ["--csv", chosen]
        self.console.echo(argv)
        try:
            target = subcheck.write_csv(report, chosen)
        except OSError as exc:
            self.console.write(f"CSV 写入失败：{exc}", "error")
            return
        self.console.write(f"CSV 已写入 {target}", "ok")

    def open_root(self) -> None:
        folder = self.dir_edit.text().strip()
        if not folder:
            self.console.write("还没有选目录。", "warn")
            return
        target = Path(folder)
        if not target.is_dir():
            self.console.write(f"目录不存在：{target}", "error")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # -------------------------------------------------------------- 打开视频

    def _selected_video(self) -> Path | None:
        """当前选中行对应的视频。选中作品行（父节点）时返回 None。"""
        item = self.tree.currentItem()
        if item is None:
            return None
        video = item.data(1, Qt.UserRole)
        return Path(str(video)) if video else None

    def _selected_entry(self) -> subcheck.EpisodeCheck | None:
        """当前选中行对应的检查结果。选中作品行时返回 None。"""
        video = self._selected_video()
        report = self._report
        if video is None or report is None:
            return None
        for entry in report.entries:
            if entry.video == video:
                return entry
        return None

    def _selected_group(self) -> subcheck.EpisodeGroup | None:
        """选中某一集就返回它所属的作品，选中作品行就返回该作品。"""
        report = self._report
        if report is None:
            return None
        entry = self._selected_entry()
        if entry is not None:
            for group in report.groups:
                if any(item is entry for item in group.episodes):
                    return group
            return None
        item = self.tree.currentItem()
        if item is None:
            return None
        key = item.data(0, Qt.UserRole)
        if not key:
            return None
        for group in report.groups:
            if self._group_key(group) == str(key):
                return group
        return None

    def _update_open_selected(self) -> None:
        self.open_selected_btn.setEnabled(not self._busy and self._selected_video() is not None)
        self.search_btn.setEnabled(
            not self._busy and self._selected_group() is not None
        )

    def open_selected(self) -> None:
        video = self._selected_video()
        if video is None:
            self.console.write("先在表格里选中一集（作品标题行没有对应视频）。", "warn")
            return
        self._reveal(video)

    def _reveal(self, video: Path) -> None:
        folder = video.parent
        if not folder.is_dir():
            self.console.write(f"目录不存在：{folder}", "error")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.console.write(f"打不开目录：{folder}", "error")
            return
        self.console.write(f"已打开 {folder}", "info")

    # -------------------------------------------------------------- 在线搜字幕

    def search_online(self) -> None:
        """按选中作品去网上找字幕。缺哪几集，补齐后表格会自己刷新出来。"""
        if self._busy:
            return
        group = self._selected_group()
        if group is None:
            self.console.write("先在表格里选中一集（或一部作品），再点「在线搜字幕」。", "warn")
            return

        entry = self._selected_entry()
        # 标题里偶尔还带着集号（`番名 - 01`），带着它去搜只能搜到那一集
        raw = (entry.parsed.title if entry is not None else "") or group.title
        title = subsearch.clean_query(raw)
        videos = [item.video for item in group.episodes]
        self.console.write(f"在线搜字幕：{title}（{len(videos)} 集）", "cmd")
        open_dialog(
            self,
            title,
            videos,
            self.console,
            self.cfg,
            self._on_subtitles_added,
        )

    def _on_subtitles_added(self) -> None:
        self.console.write("字幕已写入视频目录，重新检查一遍…", "info")
        self.scan_all()

    def _open_item(self, item: QTreeWidgetItem, _column: int) -> None:
        video = item.data(1, Qt.UserRole)
        if video:
            self._reveal(Path(str(video)))

    # ------------------------------------------------------------------ 排序

    def _on_header_clicked(self, column: int) -> None:
        """表头点了就换一种排法：同一列点第二次反转方向。"""
        if column == self._sort_column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = column
            self._sort_desc = False  # 换列时先给「最有用」的那一头，不继承上列的方向
        self._sync_sort_indicator()
        self._fill_table()

    def _sync_sort_indicator(self) -> None:
        header = self.tree.header()
        header.setSortIndicator(
            self._sort_column,
            Qt.DescendingOrder if self._sort_desc else Qt.AscendingOrder,
        )
        # 原生小三角在部分样式（Fusion + 自定义样式表）下几乎看不见，
        # 而且会和文字箭头叠在一起变成两个指示器，干脆只留文字箭头。
        header.setSortIndicatorShown(False)
        arrow = " ↓" if self._sort_desc else " ↑"
        for index, title in enumerate(COLUMNS):
            self.tree.headerItem().setText(
                index, title + (arrow if index == self._sort_column else "")
            )

    def _entry_key(self, entry: subcheck.EpisodeCheck) -> tuple:
        """按当前排序列算一行的排序键。同一列内元组长度必须一致。"""
        column = self._sort_column
        if column == 1:
            return (fs.natural_key(entry.video.name),)
        if column == 2:
            # 有内嵌的排前面（0），轨多的更靠前，同数量再按集号
            return (
                0 if entry.has_embedded else 1,
                -len(entry.embedded),
                subcheck.episode_sort_key(entry),
            )
        if column == 3:
            return (
                0 if entry.has_external else 1,
                -len(entry.external),
                -len(entry.loose),
                subcheck.episode_sort_key(entry),
            )
        if column == 4:
            # 「结论」列：无字幕 → 读取失败 → 疑似 → 仅外挂 → 仅内嵌 → 内嵌+外挂
            return (subcheck.status_rank(entry.status), subcheck.episode_sort_key(entry))
        return subcheck.episode_sort_key(entry)

    # ------------------------------------------------------------------ 呈现

    def _group_key(self, group: subcheck.EpisodeGroup) -> str:
        """折叠状态的身份：目录 + 作品名 + 首个视频文件名。

        同一部番的特典可能被拆成多个同名同目录的组（OVA 一组、NC 一组……），
        只靠前两项会互相顶掉，所以带上组的第一个视频——它在 scan 之后是固定的，
        按哪个筛选按钮看都不会变。
        """
        head = group.episodes[0].video.name if group.episodes else ""
        return f"{group.parent}\x00{group.title}\x00{head}"

    @staticmethod
    def _relative_folder(report: subcheck.CheckReport, group: subcheck.EpisodeGroup) -> str:
        """作品所在目录的名字，仅当它有助于区分时返回。

        正片往往躺在 `[DBD-Raws] 番名 [1080P][BDRip]…` 这种长目录里，名字和
        作品名重复，写进组头只是噪音；而特典分在 `NCOP&NCED` / `PV` / `menu`
        子目录，这几段短名正好能说明「这组是特典里的哪一类」。
        """
        try:
            rel = group.parent.relative_to(report.root)
        except ValueError:
            return ""
        parts = rel.parts
        if not parts:
            return ""
        last = parts[-1]
        if len(last) > 24 or last.casefold() in group.title.casefold():
            return ""
        return last

    def _collapsed_keys(self) -> set[str]:
        """刚才哪些作品是收起的。重排 / 筛选后要还原，不能一刷新全摊开。"""
        keys: set[str] = set()
        root = self.tree.invisibleRootItem()
        for index in range(root.childCount()):
            node = root.child(index)
            key = node.data(0, Qt.UserRole)
            if key and node.childCount() and not node.isExpanded():
                keys.add(str(key))
        return keys

    def _fill_table(self) -> None:
        report = self._report
        collapsed = self._collapsed_keys()
        # 整库几百部番、上千集时，直接往已显示的树上挂会边插入边重算行高，
        # 耗时从 0.1 秒涨到 8 秒。关掉重绘、屏蔽展开信号，填充完再一次性恢复。
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            if report is None:
                return
            self._build_tree(report, collapsed)
        finally:
            self.tree.blockSignals(False)
            self.tree.setUpdatesEnabled(True)
            self._sync_collapse_btn()
            self._update_open_selected()

    def _filter_mode(self) -> str:
        """当前按哪一半看：缺字幕 / 有字幕 / 全部。"""
        if self.filter_missing_btn.isChecked():
            return subcheck.FILTER_MISSING
        if self.filter_has_btn.isChecked():
            return subcheck.FILTER_HAS
        return subcheck.FILTER_ALL

    def _on_filter_clicked(self, mode: str) -> None:
        """两个按钮互斥；再点一下已经按下的那个就取消筛选。"""
        if mode == subcheck.FILTER_MISSING:
            wanted = self.filter_missing_btn.isChecked()
            self.filter_has_btn.setChecked(False)
            self.filter_missing_btn.setChecked(wanted)
        else:
            wanted = self.filter_has_btn.isChecked()
            self.filter_missing_btn.setChecked(False)
            self.filter_has_btn.setChecked(wanted)
        self._fill_table()

    def _build_tree(
        self, report: subcheck.CheckReport, collapsed: set[str]
    ) -> None:
        mode = self._filter_mode()
        # 先把每组要显示的行排好，再决定组的先后：按「结论」排序时，
        # 组头也要跟着动，否则最该看的那部作品还沉在下面。
        blocks: list[tuple[tuple, subcheck.EpisodeGroup, list[subcheck.EpisodeCheck]]] = []
        for group in report.groups:
            episodes = subcheck.filter_episodes(group.episodes, mode)
            if not episodes:
                continue
            episodes.sort(key=self._entry_key, reverse=self._sort_desc)
            anchor = self._entry_key(episodes[0])
            blocks.append(((anchor, group.title.casefold(), str(group.parent)), group, episodes))
        blocks.sort(key=lambda block: block[0], reverse=self._sort_desc)

        shown = 0
        # 先把节点搭在内存里、不挂到视图上：已显示的树里每 setText 一次都会重算
        # 行高与跨列区域，整库上千集会从 0.1 秒拖到 8 秒。搭完一次性挂上去。
        pending: list[tuple[QTreeWidgetItem, str]] = []
        for _key, group, episodes in blocks:
            node = QTreeWidgetItem()
            node.setFirstColumnSpanned(True)

            folder = self._relative_folder(report, group)
            # 收起时也想知道缺的是哪几集，所以缺集号写进组头（文案规则在 core 里）。
            # 只看「有字幕」时组头仍按整部作品写：屏上只剩有字幕的那几集，
            # 组头再报「全部有字幕」就成了假话——这部番其实还缺着几集。
            head = group.episodes if mode == subcheck.FILTER_HAS else episodes
            node.setText(0, subcheck.group_head_text(group, head, folder))
            node.setToolTip(
                0, f"{group.parent}\n{group.header_text()}\n单击左侧三角收起/展开"
            )

            head_font = QFont(self.tree.font())
            head_font.setBold(True)
            node.setFont(0, head_font)
            # 组头底色比交替行明显：作品行要一眼能看出「这是另一部番」
            shade = theme.qc("group_row")
            text_color = theme.qc("text")
            for column in range(len(COLUMNS)):
                node.setBackground(column, shade)
                node.setForeground(column, text_color)
            node.setSizeHint(0, QSize(0, GROUP_HEIGHT))
            key = self._group_key(group)
            node.setData(0, Qt.UserRole, key)
            # 作品行本身没有视频，但仍可选中：点上去按钮会置灰，反馈更清楚
            node.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)

            for entry in episodes:
                self._add_row(entry, node)
                shown += 1

            pending.append((node, key))

        if shown == 0:
            empty = {
                subcheck.FILTER_MISSING: "所有视频都有字幕",
                subcheck.FILTER_HAS: "没有带字幕的视频（全都缺字幕）",
            }.get(mode, "没有可显示的视频")
            item = QTreeWidgetItem()
            item.setFirstColumnSpanned(True)
            item.setText(0, empty)
            item.setForeground(0, theme.qc("muted_ink"))
            item.setFlags(Qt.ItemIsEnabled)
            pending.append((item, ""))

        if not pending:
            return
        self.tree.addTopLevelItems([node for node, _key in pending])
        for node, key in pending:
            # 跨列标志要在节点进了视图之后再设一次才会生效（离线时只记了个标志位）
            node.setFirstColumnSpanned(True)
            if node.childCount():
                # 新建的树节点默认是收起的，这里显式展开；
                # 只有用户刚才收起过的那几部保持收起
                node.setExpanded(key not in collapsed)

    def _add_row(self, entry: subcheck.EpisodeCheck, parent: QTreeWidgetItem) -> None:
        item = QTreeWidgetItem(parent)
        item.setSizeHint(0, QSize(0, ROW_HEIGHT))

        item.setText(0, entry.episode_label)
        item.setToolTip(0, f"{entry.parsed.describe()}　{entry.status}")
        if not entry.ok:
            item.setForeground(
                0,
                theme.qc("bad") if entry.status in {
                    subcheck.STATUS_NONE, subcheck.STATUS_ERROR
                } else theme.qc("loose"),
            )

        item.setText(1, entry.video.name)
        item.setToolTip(1, entry.detail)
        item.setData(1, Qt.UserRole, str(entry.video))

        item.setText(2, entry.embedded_text)
        item.setToolTip(2, entry.detail)
        if entry.has_embedded:
            item.setForeground(2, theme.qc("ok"))
        elif entry.embedded_text in {"无", "未支持", "未检查"}:
            item.setForeground(2, theme.qc("muted_ink"))

        item.setText(3, entry.external_text)
        item.setToolTip(3, entry.detail)
        if entry.has_external:
            item.setForeground(3, theme.qc("ok"))
        elif entry.loose:
            item.setForeground(3, theme.qc("loose"))
        else:
            item.setForeground(3, theme.qc("muted_ink"))

        item.setText(4, entry.status)
        item.setToolTip(4, entry.detail)
        item.setForeground(
            4,
            {
                subcheck.STATUS_BOTH: theme.qc("ok"),
                subcheck.STATUS_EMBEDDED: theme.qc("ok"),
                subcheck.STATUS_EXTERNAL: theme.qc("ok"),
                subcheck.STATUS_LOOSE: theme.qc("loose"),
                subcheck.STATUS_PARTIAL: theme.qc("loose"),
                subcheck.STATUS_NONE: theme.qc("bad"),
                subcheck.STATUS_ERROR: theme.qc("bad"),
            }.get(entry.status, theme.qc("idle")),
        )

    # ------------------------------------------------------------------ 折叠

    def _group_nodes(self) -> list[QTreeWidgetItem]:
        root = self.tree.invisibleRootItem()
        nodes = [root.child(index) for index in range(root.childCount())]
        return [node for node in nodes if node.childCount()]

    def _toggle_collapse_all(self) -> None:
        """有展开的就全收起，全收了就全展开。"""
        nodes = self._group_nodes()
        if not nodes:
            return
        collapse = any(node.isExpanded() for node in nodes)
        self.tree.blockSignals(True)
        for node in nodes:
            node.setExpanded(not collapse)
        self.tree.blockSignals(False)
        self._sync_collapse_btn()

    def _sync_collapse_btn(self, *_args) -> None:
        nodes = self._group_nodes()
        if not nodes:
            self.collapse_btn.setText("全部折叠")
            self.collapse_btn.setEnabled(False)
            return
        expanded = any(node.isExpanded() for node in nodes)
        self.collapse_btn.setText("全部折叠" if expanded else "全部展开")
        self.collapse_btn.setEnabled(not self._busy)

    def _remember(self) -> None:
        self.cfg.subcheck_dir = self.dir_edit.text().strip()
        self.cfg.subcheck_recursive = self.recursive.isChecked()
        self.cfg.subcheck_embedded = self.embedded.isChecked()
        self.cfg.subcheck_external = self.external.isChecked()
        try:
            self.cfg.save()
        except OSError as exc:
            self.console.write(f"配置保存失败：{exc}", "warn")

    def refresh_theme(self) -> None:
        """白天 / 黑夜切换后：重铺结果树的行颜色与组头底色。"""
        self._fill_table()

    def is_busy(self) -> bool:
        return self._busy
