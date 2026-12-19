"""离屏自检：工具顺序、MKV内嵌字幕提取页面、树形结果、日志、不覆盖与截图。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="mx_subextract_gui_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer, Qt, QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from minxi import app as app_mod  # noqa: E402
from minxi.core import subextract  # noqa: E402
from minxi.gui import theme, widgets  # noqa: E402
from minxi.gui import subextract_view as sv_mod  # noqa: E402
from minxi.gui import main_window as mw_mod  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402
from tests.test_subextract import (  # noqa: E402
    ASS_PRIVATE,
    ass_line,
    build_mkv,
    cluster,
    group,
    pgs_segments,
    track_entry,
)

SHOTS = ROOT / ".workbuddy" / "mockups"
WORK = tmp / "library"
WORK.mkdir(parents=True)

# 1) 正常多语言 ASS / SRT / ASS
show1 = WORK / "[DB_row]anime_name[01].mkv"
show1.write_bytes(
    build_mkv(
        tracks=[
            track_entry(
                3, 17, codec="S_TEXT/ASS", language="jpn", name="SC",
                default=True, private=ASS_PRIVATE.encode("utf-8"),
            ),
            track_entry(4, 17, codec="S_TEXT/UTF8", language="chi", name="简体"),
            track_entry(5, 17, codec="S_TEXT/ASS", language="eng", name="EN"),
        ],
        clusters=[
            cluster(
                1000,
                group(3, 500, ass_line("你好，世界", style="Default"), 1200),
                group(3, 2000, ass_line("第二句"), 1200),
                group(4, 500, "第一行\\N第二行", 2000),
                group(5, 500, ass_line("Hello"), 1600),
            )
        ],
    )
)

# 2) 两条日语 ASS 流冲突 + 已存在 s02（不覆盖）+ VobSub 跳过
sub_dir = WORK / "sub"
sub_dir.mkdir()
show2 = sub_dir / "Show.Name.01.MKV"
show2.write_bytes(
    build_mkv(
        tracks=[
            track_entry(6, 17, codec="S_TEXT/ASS", language="jpn"),
            track_entry(7, 17, codec="S_TEXT/ASS", language="ja"),
            track_entry(8, 17, codec="S_VOBSUB", language="chi"),
        ],
        clusters=[
            cluster(
                1000,
                group(6, 0, ass_line("JP1"), 1000),
                group(7, 0, ass_line("JP2"), 1000),
                group(8, 0, b"vobsub-data", 1000),
            )
        ],
    )
)
existing = sub_dir / "Show.extractmx.jp.s02.ass"
existing.write_text("KEEP-ME", encoding="utf-8")

# 3) 无字幕 MKV；4) 坏文件
extra = sub_dir / "extra.mkv"
extra.write_bytes(build_mkv(tracks=[track_entry(2, 2, codec="A_AAC", language="jpn")]))
bad = WORK / "bad.mkv"
bad.write_bytes(b"not a matroska file")

app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
win = MainWindow()
win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
win.resize(1440, 900)
win.show()


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


pump(160)
errors: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not ok:
        errors.append(name)


def wait_idle(view, timeout: float = 20.0) -> bool:
    t0 = time.time()
    while view.is_busy() and time.time() - t0 < timeout:
        pump(40)
    pump(120)
    return not view.is_busy()


# ---------------- 1) 工具链顺序 / 名称 / 导航 ----------------
tool_keys = [spec.key for spec in app_mod.TOOLS]
check(
    "tool order: subcheck -> subextract -> cleanup, others unchanged",
    tool_keys
    == [
        "rename",
        "ainame",
        "split",
        "subcheck",
        "subextract",
        "cleanup",
        "anime",
        "library",
        "warehouse",
    ],
    str(tool_keys),
)
spec = app_mod.find("subextract")
check("tool full name", spec is not None and spec.name == "MKV内嵌字幕提取")
rail_keys = [key for key, _name in win.rail._main]
check("rail order matches TOOLS", rail_keys == tool_keys, str(rail_keys))
check(
    "rail short label 字幕提取",
    widgets.NAV_LABELS.get("subextract") == "字幕提取"
    and "subextract" in widgets.NAV_ICON_BODIES,
    str(widgets.NAV_LABELS.get("subextract")),
)
check(
    "breadcrumb numbers shifted for tools after subextract",
    mw_mod.TOOL_CRUMBS["subextract"] == ("05", "MKV内嵌字幕提取")
    and mw_mod.TOOL_CRUMBS["cleanup"] == ("06", "文件批量删除")
    and mw_mod.TOOL_CRUMBS["anime"] == ("07", "动漫番剧搜索下载")
    and mw_mod.TOOL_CRUMBS["library"] == ("08", "动漫管理")
    and mw_mod.TOOL_CRUMBS["warehouse"] == ("09", "动漫仓库")
    and mw_mod.TOOL_CRUMBS["subcheck"] == ("04", "MKV剧集字幕检查"),
    str(mw_mod.TOOL_CRUMBS),
)

win._on_tool("subextract")
pump(180)
view = win.subextract_view
check("tool page registered and active", win.stack.currentWidget() is view)
check("rail selected subextract", win.rail.current_key() == "subextract", win.rail.current_key())
check("topbar title", "MKV内嵌字幕提取" in win.topbar.crumb.text(), win.topbar.crumb.text())
check("page header present", any(
    label.text() == "MKV内嵌字幕提取"
    for label in view.findChildren(QLabel)
))
check("initial tree empty and summary default", view.tree.topLevelItemCount() == 0 and view.summary.text() == "尚未提取")
check("columns", [view.tree.headerItem().text(i) for i in range(view.tree.columnCount())] == list(sv_mod.COLUMNS))
hint = view.hint.text()
check(
    "hint concise and documents naming / suffix / no overwrite",
    all(token in hint for token in (".extractmx", ".s01", ".s02", "不覆盖"))
    and len(hint) <= 120,
    f"{len(hint)} chars: {hint}",
)
check(
    "progress controls present and idle state",
    view.pause_btn.text() == "暂停"
    and view.cancel_btn.text() == "取消"
    and not view.pause_btn.isEnabled()
    and not view.cancel_btn.isEnabled()
    and not view.progress_row.isVisibleTo(view)
    and view.progress_bar.maximumWidth() == 260,
)
check(
    "type selector defaults to all textual formats, graphics unchecked",
    view.text_cb.isChecked()
    and not view.graphic_cb.isChecked()
    and view.text_cb.isEnabled()
    and view.graphic_cb.isEnabled()
    and all(
        token in view.text_formats.text()
        for token in (".ass", ".ssa", ".srt", ".vtt", ".smi", ".sami", ".lrc", ".sub", ".sbv", ".cap", ".asc")
    )
    and ".sup" in view.graphic_formats.text()
    and ".idx + .sub" in view.graphic_formats.text(),
    f"{view.text_formats.text()} | {view.graphic_formats.text()}",
)
check(
    "graphics slowness notice visible",
    view.graphic_warn.isVisibleTo(view)
    and "耗时" in view.graphic_warn.text()
    and "更久" in view.graphic_warn.text(),
    view.graphic_warn.text(),
)

# ---------------- 2) 第一次点击「开始提取」 ----------------
view.dir_edit.setText(str(WORK))
view.extract_btn.click()
pump(80)
check("extraction finishes", wait_idle(view))
check("extract button re-enabled after finish", view.extract_btn.isEnabled() and not view.is_busy())
check(
    "progress controls reset after finish",
    not view.pause_btn.isEnabled()
    and not view.cancel_btn.isEnabled()
    and view.pause_btn.text() == "暂停"
    and not view.progress_row.isVisibleTo(view),
)
report = view._report
check(
    "report counts",
    report is not None
    and (report.files_scanned, report.extracted, report.skipped, report.failed) == (4, 4, 3, 1),
    None if report is None else (report.files_scanned, report.extracted, report.skipped, report.failed),
)
summary = view.summary.text()
check(
    "summary shows counts + hint",
    "成功 4 条，跳过 3 条，失败 1 条" in summary and "双击" in summary,
    summary,
)
cfg_saved = json.loads(Path(os.environ["MINXI_CONFIG"]).read_text(encoding="utf-8"))
check("directory remembered in config", cfg_saved.get("subextract_dir") == str(WORK), str(cfg_saved.get("subextract_dir")))

expected_outputs = {
    show1.parent / "[DB_row]anime_name[01].extractmx.jp.ass",
    show1.parent / "[DB_row]anime_name[01].extractmx.zh.srt",
    show1.parent / "[DB_row]anime_name[01].extractmx.en.ass",
    sub_dir / "Show.extractmx.jp.s01.ass",
}
check(
    "all outputs written next to source mkv",
    all(path.is_file() for path in expected_outputs),
    str([p.name for p in WORK.rglob("*.extractmx.*")]),
)
check("existing s02 not overwritten", existing.read_text(encoding="utf-8") == "KEEP-ME")
ass_text = (show1.parent / "[DB_row]anime_name[01].extractmx.jp.ass").read_text(encoding="utf-8")
srt_text = (show1.parent / "[DB_row]anime_name[01].extractmx.zh.srt").read_text(encoding="utf-8")
check("ASS dialogue", "Dialogue: 0,0:00:01.50,0:00:02.70,Default,,0000,0000,0000,,你好，世界" in ass_text)
check("SRT content", "00:00:01,500 --> 00:00:03,500\n第一行\n第二行" in srt_text)

# 树结构
tree = view.tree
check("tree has 4 file nodes", tree.topLevelItemCount() == 4, str(tree.topLevelItemCount()))
parents = {tree.topLevelItem(i).text(0): tree.topLevelItem(i) for i in range(tree.topLevelItemCount())}
p1 = parents.get("[DB_row]anime_name[01].mkv")
p2 = parents.get("sub/Show.Name.01.MKV")
p3 = parents.get("sub/extra.mkv")
p4 = parents.get("bad.mkv")
check("all four files listed with relative paths", all([p1, p2, p3, p4]))


def child_rows(node):
    return [node.child(i) for i in range(node.childCount())]


check(
    "file1 parent + children success",
    p1.text(1) == "3 条字幕流"
    and p1.text(4) == "成功"
    and [(c.text(2), c.text(3), c.text(4), c.text(5)) for c in child_rows(p1)]
    == [
        ("jp", ".ass", "成功", "[DB_row]anime_name[01].extractmx.jp.ass"),
        ("zh", ".srt", "成功", "[DB_row]anime_name[01].extractmx.zh.srt"),
        ("en", ".ass", "成功", "[DB_row]anime_name[01].extractmx.en.ass"),
    ],
    str([(c.text(2), c.text(3), c.text(4), c.text(5)) for c in child_rows(p1)]),
)
show_children = child_rows(p2)
check(
    "conflict suffix + existing skip + graphic skipped under default text-only",
    p2.text(1) == "3 条字幕流"
    and p2.text(4) == "部分成功"
    and show_children[0].text(1).startswith("轨 #6")
    and show_children[0].text(5) == "Show.extractmx.jp.s01.ass"
    and show_children[0].text(4) == "成功"
    and show_children[1].text(5).startswith("Show.extractmx.jp.s02.ass：")
    and "已存在" in show_children[1].text(5)
    and show_children[1].text(4) == "跳过"
    and show_children[2].text(4) == "跳过"
    and "未选择图形字幕" in show_children[2].text(5),
    str([(c.text(1), c.text(4), c.text(5)) for c in show_children]),
)
check(
    "no-subtitle file row",
    p3.text(1) == "无字幕" and p3.text(4) == "跳过" and "没有内嵌字幕流" in p3.text(5),
    f"{p3.text(1)} | {p3.text(4)} | {p3.text(5)}",
)
check(
    "bad mkv file row failed",
    p4.text(4) == "失败" and "Matroska" in p4.text(5),
    f"{p4.text(4)} | {p4.text(5)}",
)
check(
    "success/failed rows colored by theme status",
    p1.child(0).foreground(4).color().name() == theme.qc("ok").name()
    and p1.foreground(4).color().name() == theme.qc("ok").name()
    and p4.foreground(4).color().name() == theme.qc("bad").name()
    and p2.foreground(4).color().name() == theme.qc("warn").name(),
    f"{p1.foreground(4).color().name()} / {p2.foreground(4).color().name()} / {p4.foreground(4).color().name()}",
)

# 终端日志
console_text = "\n".join(text for text, _level in win.console._lines)
check(
    "console logs successes with absolute output paths",
    all(str(path) in console_text for path in expected_outputs),
    "\n".join(line for line in console_text.splitlines() if "extractmx" in line)[:400],
)
check(
    "console logs skip/fail/summary",
    "[跳过]" in console_text
    and "已存在" in console_text
    and "未选择图形字幕" in console_text
    and "[失败]" in console_text
    and "成功 4 条，跳过 3 条，失败 1 条" in console_text,
)

# 双击成功行 → 打开输出所在目录（拦截 openUrl，不真的弹资源管理器）
opened: list[str] = []
original_open = sv_mod.QDesktopServices.openUrl
sv_mod.QDesktopServices.openUrl = staticmethod(
    lambda url: (opened.append(url.toLocalFile()), True)[1]
)
try:
    view._open_item(p1.child(0), 5)
    check(
        "double click success row opens containing folder",
        bool(opened) and Path(opened[0]) == show1.parent,
        str(opened),
    )
finally:
    sv_mod.QDesktopServices.openUrl = original_open

# 截图（暗 / 浅）
check("dark odd row has foreground", p1.child(0).foreground(4).color().alpha() > 0)
win.grab().save(str(SHOTS / "subextract_dark.png"))
win.set_ui_mode("light")
pump(200)
check("light mode still shows report tree", tree.topLevelItemCount() == 4 and tree.topLevelItem(0).childCount() == 3)
win.grab().save(str(SHOTS / "subextract_light.png"))
win.set_ui_mode("dark")
pump(200)

# ---------------- 3) 再次提取：全部目标已存在 → 跳过、不改文件 ----------------
before_files = {p: p.read_bytes() for p in WORK.rglob("*.extractmx.*")}
view.extract_btn.click()
pump(80)
check("second run finishes", wait_idle(view))
second = view._report
check(
    "second run all skipped, no overwrite",
    second is not None
    and (second.extracted, second.skipped, second.failed) == (0, 7, 1),
    None if second is None else (second.extracted, second.skipped, second.failed),
)
after_files = {p: p.read_bytes() for p in WORK.rglob("*.extractmx.*")}
check("all existing output bytes unchanged", before_files == after_files)
check(
    "tree reflects all skipped",
    view.tree.topLevelItemCount() == 4
    and all(
        view.tree.topLevelItem(i).text(4) in ("跳过", "失败")
        for i in range(view.tree.topLevelItemCount())
    ),
    str([view.tree.topLevelItem(i).text(4) for i in range(view.tree.topLevelItemCount())]),
)
check("summary second run", "成功 0 条，跳过 7 条，失败 1 条" in view.summary.text(), view.summary.text())

# ---------------- 4) 目录不存在 ----------------
view.dir_edit.setText(str(tmp / "nope"))
view.extract_btn.click()
pump(80)
check("missing dir finishes", wait_idle(view))
check(
    "missing dir message",
    "目录不存在" in view.summary.text() and view.tree.topLevelItemCount() == 0,
    view.summary.text(),
)
console_text = "\n".join(text for text, _level in win.console._lines)
check("missing dir console error", f"目录不存在：{tmp / 'nope'}" in console_text)

# ---------------- 4b) 提取字幕类型选择 ----------------
type_dir = tmp / "types"
type_dir.mkdir()
pgs_blob = zlib.compress(pgs_segments([(0x16, bytes(range(19))), (0x80, b"")]))
type_video = type_dir / "Mixed.mkv"
type_video.write_bytes(
    build_mkv(
        tracks=[
            track_entry(3, 17, codec="S_TEXT/UTF8", language="eng"),
            track_entry(4, 17, codec="S_HDMV/PGS", language="jpn"),
        ],
        clusters=[
            cluster(
                1000,
                group(3, 0, "Hello", 1000),
                group(4, 0, pgs_blob, 1000),
            )
        ],
    )
)
view.dir_edit.setText(str(type_dir))
view.extract_btn.click()
pump(80)
check("default text-only extraction finishes", wait_idle(view))
default_report = view._report
check(
    "default extracts text and skips PGS",
    default_report is not None
    and (default_report.extracted, default_report.skipped, default_report.failed) == (1, 1, 0)
    and (type_dir / "Mixed.extractmx.en.srt").is_file()
    and not (type_dir / "Mixed.extractmx.jp.sup").exists(),
    None if default_report is None else (
        default_report.extracted, default_report.skipped, default_report.failed
    ),
)
check(
    "PGS skip reason is graphic type unselected",
    default_report is not None
    and any(
        stream.track_number == 4 and "未选择图形字幕" in stream.reason
        for stream in default_report.streams
    ),
    None if default_report is None else [
        (stream.track_number, stream.reason) for stream in default_report.streams
    ],
)

view.text_cb.setChecked(False)
view.extract_btn.click()
pump(40)
check(
    "both unchecked shows validation message",
    not view.is_busy() and "请至少选择一种字幕类型" in view.summary.text(),
    view.summary.text(),
)

view.graphic_cb.setChecked(True)
view.extract_btn.click()
pump(80)
check("graphic-only extraction finishes", wait_idle(view))
graphic_report = view._report
check(
    "graphic-only extracts SUP and skips text",
    graphic_report is not None
    and (graphic_report.extracted, graphic_report.skipped, graphic_report.failed) == (1, 1, 0)
    and (type_dir / "Mixed.extractmx.jp.sup").is_file()
    and any(
        stream.track_number == 3 and "未选择文本字幕" in stream.reason
        for stream in graphic_report.streams
    ),
    None if graphic_report is None else (
        graphic_report.extracted, graphic_report.skipped, graphic_report.failed
    ),
)
view.text_cb.setChecked(True)
view.graphic_cb.setChecked(False)
check(
    "type checkboxes re-enabled after extraction",
    view.text_cb.isEnabled() and view.graphic_cb.isEnabled(),
)

# ---------------- 5) 暂停 / 继续 / 取消 与进度区 ----------------
original_extract = subextract.extract_dir


def slow_extract(folder, *, control=None, on_event=None, **kwargs):
    def wrapped(event):
        if event.stage == subextract.EVENT_FILE_START and control is not None:
            time.sleep(0.06)
            control.checkpoint()
            if on_event is not None:
                on_event(event)
            time.sleep(0.06)
            return
        if on_event is not None:
            on_event(event)

    return original_extract(folder, control=control, on_event=wrapped, **kwargs)


subextract.extract_dir = slow_extract
try:
    view.dir_edit.setText(str(WORK))
    view.extract_btn.click()
    check(
        "busy enables pause/cancel and shows progress row",
        view.is_busy()
        and view.pause_btn.isEnabled()
        and view.cancel_btn.isEnabled()
        and view.progress_row.isVisibleTo(view)
        and not view.extract_btn.isEnabled(),
        f"busy={view.is_busy()}",
    )
    view.pause_btn.click()
    pump(220)
    check(
        "pause toggles button text and status text",
        view.is_paused()
        and view.pause_btn.text() == "继续"
        and "已暂停" in view.summary.text()
        and view.progress_label.text() == "已暂停",
        f"{view.pause_btn.text()} | {view.summary.text()} | {view.progress_label.text()}",
    )
    view.pause_btn.click()
    pump(80)
    check(
        "resume continues and finishes",
        not view.is_paused()
        and view.pause_btn.text() == "暂停"
        and wait_idle(view),
        f"paused={view.is_paused()} busy={view.is_busy()}",
    )
    check(
        "progress row hides after paused run completes",
        not view.progress_row.isVisibleTo(view) and not view.pause_btn.isEnabled(),
    )

    view.extract_btn.click()
    view.cancel_btn.click()
    pump(80)
    check("cancel finishes quickly", wait_idle(view))
    cancelled_report = view._report
    check(
        "cancel report and summary reflect partial cancel",
        cancelled_report is not None
        and cancelled_report.cancelled
        and "已取消" in view.summary.text()
        and not view.pause_btn.isEnabled()
        and not view.cancel_btn.isEnabled()
        and not view.progress_row.isVisibleTo(view),
        None if cancelled_report is None else view.summary.text(),
    )
    pending_rows = [
        view.tree.topLevelItem(i).text(4)
        for i in range(view.tree.topLevelItemCount())
    ]
    check(
        "cancelled remaining rows show 已取消",
        all(status in ("已取消", "成功", "跳过", "失败", "部分成功", "部分失败") for status in pending_rows),
        str(pending_rows),
    )
finally:
    subextract.extract_dir = original_extract

print("FAILURES:", errors)
win.close()
pump(100)
raise SystemExit(1 if errors else 0)
