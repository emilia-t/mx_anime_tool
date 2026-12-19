"""离屏自检：动漫仓库搜索框 / 观看历史、详情播放进度与上次播放集数、续播。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
tmp = Path(tempfile.mkdtemp(prefix="mx_watch_features_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import library as library_mod  # noqa: E402
from minxi.core import watch as watch_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

MEDIA = ROOT / ".workbuddy" / "mockups" / "playercheck"
work_dir = tmp / "Show"
work_dir.mkdir(parents=True)
shutil.copyfile(MEDIA / "demo.mkv", work_dir / "Show - 01.mkv")
shutil.copyfile(MEDIA / "demo.ass", work_dir / "Show - 01.ass")
shutil.copyfile(MEDIA / "clip.mp4", work_dir / "Show - 02.mp4")
shutil.copyfile(MEDIA / "clip.srt", work_dir / "Show - 02.srt")


def make_resource(name: str, episode: int, label: str) -> dict:
    target = work_dir / name
    return {
        "kind": "video",
        "type": "episode",
        "rel": name,
        "name": name,
        "episode": episode,
        "season": None,
        "label": label,
        "type_label": "正片",
        "size": target.stat().st_size,
        "resolution": "1920x1080",
    }


resources = [make_resource("Show - 01.mkv", 1, "01"), make_resource("Show - 02.mp4", 2, "02")]
work = {
    "id": "tv:Show",
    "title": "测试番剧",
    "folder": "Show",
    "category": "tv",
    "category_label": "番剧",
    "path": str(work_dir),
    "resources": resources,
    "accessories": [],
    "stats": {
        "episode_count": 2,
        "movie_count": 0,
        "video_count": 2,
        "subtitle_video_count": 2,
        "resource_count": 2,
        "accessory_count": 0,
        "cd_album_count": 0,
        "total_size": sum(r["size"] for r in resources),
    },
    "metadata": {"id": 123, "name_cn": "测试番剧", "name": "Test Anime", "date": "2024-01-01"},
}
other_dir = tmp / "Other"
other_dir.mkdir()
work2 = dict(
    work,
    id="tv:Other",
    title="Another Show",
    folder="Other",
    path=str(other_dir),
    resources=[],
    stats=dict(work["stats"], episode_count=1, video_count=1, resource_count=0),
    metadata={"id": 456, "name_cn": "另一部作品", "name": "Another Show", "date": "2024-02-02"},
)
index_path = tmp / "index.json"
library_mod.save_index(
    {"version": 1, "works": [work, work2], "built_at": "2026-12-19", "build_mode": "local"},
    index_path,
)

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


pump(150)
errors: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not ok:
        errors.append(name)


win.cfg.library_index_path = str(index_path)
win._on_tool("warehouse")
pump(150)
cards = win.warehouse_view.cards

# ---------------- 1) 动漫仓库搜索框 ----------------
check("search box exists", cards.search_edit.placeholderText().startswith("搜索"), cards.search_edit.placeholderText())
check("initial cards", cards.card_count() == 2, str(cards.card_count()))
cards.search_edit.setText("Another")
pump(80)
check("search filters cards", cards.card_count() == 1 and cards._cards[0].work_id == "tv:Other", str(cards.card_count()))
check("search meta shows match count", "匹配 1 / 2" in cards.meta_label.text(), cards.meta_label.text())
cards.search_edit.setText("不存在zzz")
pump(80)
check(
    "search empty state",
    cards.card_count() == 0 and cards._empty is not None and "没有找到匹配" in cards._empty.text(),
    cards._empty.text() if cards._empty else "no empty",
)
cards.search_edit.setText("测试番剧")
pump(80)
check("search matches metadata/title", cards.card_count() == 1 and cards._cards[0].work_id == "tv:Show")
cards.search_edit.clear()
pump(80)
check("search clear restores cards", cards.card_count() == 2, str(cards.card_count()))
# 搜索与类别筛选组合
cards.set_filter(library_mod.CATEGORY_MOVIE)
pump(60)
check("category + search combine", cards.card_count() == 0)
cards.set_filter("all")
pump(60)

# ---------------- 2) 观看历史初始为空 ----------------
check("history initially empty", cards.history_count() == 0, str(cards.history_count()))
check("history hint visible", cards.history_hint.isVisible() and not cards.history_scroll.isVisible())

# ---------------- 3) 动漫管理详情默认值 ----------------
win._on_tool("library")
pump(150)
lv = win.library_view
check("works tree has last-played column", lv.works_tree.columnCount() == 7 and lv.works_tree.headerItem().text(6) == "上次播放")
last_vals = [lv.works_tree.topLevelItem(i).text(6) for i in range(lv.works_tree.topLevelItemCount())]
check("default last episode is 还未播放", last_vals == ["还未播放", "还未播放"], str(last_vals))
check("detail tree has progress column", lv.detail_tree.columnCount() == 5 and lv.detail_tree.headerItem().text(4) == "播放进度")
row_vals = [
    [lv.detail_tree.topLevelItem(i).text(c) for c in range(lv.detail_tree.columnCount())]
    for i in range(lv.detail_tree.topLevelItemCount())
]
check("video rows default progress 00:00:00", len(row_vals) == 2 and all(r[4] == "00:00:00" for r in row_vals), str(row_vals))

# 详情抽屉默认值
win._on_tool("warehouse")
pump(100)
win._on_warehouse_work_selected("tv:Show")
pump(320)
panel = win.detail_panel
check("detail last episode default", panel.playback_label.text() == "上次播放：还未播放", panel.playback_label.text())
panel_rows = [e for e in panel.resource_list._entries if e[0] == "row"]
check(
    "detail videos default progress hidden",
    len(panel_rows) == 2
    and all(e[5] == "" for e in panel_rows)
    and all("上次播放进度" not in e[4] for e in panel_rows),
    str([(e[4], e[5]) for e in panel_rows]),
)
check(
    "autosave timer is 6s periodic",
    win.WATCH_AUTOSAVE_MS == 6000
    and win._watch_timer.interval() == 6000
    and not win._watch_timer.isSingleShot()
    and win._watch_timer.isActive(),
    f"interval={win._watch_timer.interval()} single={win._watch_timer.isSingleShot()} active={win._watch_timer.isActive()}",
)

# ---------------- 4) 播放一集：保存进度、历史与上次播放 ----------------
win._play_warehouse_work("tv:Show")
pump(200)
view = list(win._players.values())[-1]
for _ in range(60):
    if view.player.position() >= 1100:
        break
    pump(35)
check("playback started", view._play_state == "playing" and view.player.position() >= 1100, f"state={view._play_state} pos={view.player.position()}")
view.play_pause()
pump(180)
saved_pos = view.player.position()
saved_clock = watch_mod.format_clock(saved_pos)
check("paused with saved progress", saved_pos > 0, str(saved_pos))
watch_file = Path(os.environ["APPDATA"]) / "minxi" / "watch.json"
raw_pause = json.loads(watch_file.read_text(encoding="utf-8")) if watch_file.is_file() else {}
pause_pos = raw_pause.get("videos", {}).get(watch_mod.video_key(work_dir / "Show - 01.mkv"), {}).get("position_ms", -1)
check(
    "pause saves progress to disk immediately",
    abs(int(pause_pos) - saved_pos) <= 200 and int(pause_pos) > 0,
    f"disk={pause_pos} saved={saved_pos}",
)
check(
    "watch stores video progress and last episode",
    win.watch.video_position(work_dir / "Show - 01.mkv") == saved_pos
    and win.watch.work_last("tv:Show")["episode_label"] == "第01话",
    str(win.watch.work_last("tv:Show")),
)
check("watch history has one work", len(win.watch.history()) == 1 and win.watch.history()[0]["work_id"] == "tv:Show")
check("watch flushed to disk", watch_file.is_file(), str(watch_file))
if watch_file.is_file():
    raw = json.loads(watch_file.read_text(encoding="utf-8"))
    check(
        "watch file json records progress",
        raw["works"]["tv:Show"]["episode_label"] == "第01话"
        and abs(raw["videos"][watch_mod.video_key(work_dir / "Show - 01.mkv")]["position_ms"] - saved_pos) <= 200,
    )

# 仓库历史条
win._on_tool("warehouse")
pump(180)
check("history chip shown", cards.history_count() == 1 and cards.history_scroll.isVisible() and not cards.history_hint.isVisible())
chip = cards._history_chips[0]
check(
    "history chip content",
    chip.work_id == "tv:Show" and chip.title == "测试番剧" and chip.episode == "第01话" and chip.position_ms == saved_pos,
    f"{chip.title} {chip.episode} {chip.position_ms}",
)
# 搜索与历史互不影响
cards.search_edit.setText("Another")
pump(60)
check("search keeps history chips", cards.history_count() == 1 and cards.card_count() == 1)
cards.search_edit.clear()
pump(60)

# 动漫管理列更新
win._on_tool("library")
pump(160)
last_vals = [lv.works_tree.topLevelItem(i).text(6) for i in range(lv.works_tree.topLevelItemCount())]
check("last episode updated in library", last_vals == ["第01话", "还未播放"], str(last_vals))
row_vals = [
    [lv.detail_tree.topLevelItem(i).text(c) for c in range(lv.detail_tree.columnCount())]
    for i in range(lv.detail_tree.topLevelItemCount())
]
check(
    "library video progress updated and other default",
    row_vals[0][4] == saved_clock and row_vals[1][4] == "00:00:00",
    str([r[4] for r in row_vals]) + f" expect {saved_clock}",
)

# 详情抽屉更新
win._on_tool("warehouse")
pump(100)
win._on_warehouse_work_selected("tv:Show")
pump(320)
check("detail shows last episode", panel.playback_label.text() == "上次播放：第01话", panel.playback_label.text())
check("detail tooltip has progress", saved_clock in panel.playback_label.toolTip(), panel.playback_label.toolTip())
check("play button tooltip mentions resume", "继续播放上次" in panel.play_btn.toolTip(), panel.play_btn.toolTip())
panel_rows = [e for e in panel.resource_list._entries if e[0] == "row"]
check(
    "detail progress updated and second video hidden",
    panel_rows[0][5] == saved_clock
    and panel_rows[1][5] == ""
    and "上次播放进度" in panel_rows[0][4]
    and "上次播放进度" not in panel_rows[1][4],
    str([e[5] for e in panel_rows]) + f" expect {saved_clock}, ''",
)

# ---------------- 5) 从仓库历史继续播放（续播到上次位置） ----------------
old_players = len(win._players)
chip = cards._history_chips[0]
chip.clicked.emit(chip.work_id, chip.path)
pump(220)
check("history click opens new player", len(win._players) == old_players + 1, str(len(win._players)))
view2 = list(win._players.values())[-1]
check("resume pending set", view2._pending_resume_ms == saved_pos or view2._resume_applied, f"pending={view2._pending_resume_ms} applied={view2._resume_applied}")
pump(250)
pos2 = view2.player.position()
check(
    "resumes near saved position",
    view2._resume_applied and pos2 >= saved_pos,
    f"pos={pos2} saved={saved_pos} state={view2._play_state}",
)

# 立即播放优先上次那一集
view2.play_pause()
pump(120)
win._on_tool("warehouse")
pump(100)
win._play_warehouse_work("tv:Show")
pump(220)
view3 = list(win._players.values())[-1]
check(
    "immediate play opens last played episode",
    view3._video_path is not None
    and os.path.normcase(str(view3._video_path)) == os.path.normcase(str(work_dir / "Show - 01.mkv")),
    str(view3._video_path),
)

# ---------------- 6) 每 6 秒自动保存（手动触发定时器槽） ----------------
pump(160)
key_video = watch_mod.video_key(work_dir / "Show - 01.mkv")
auto_pos = view3.player.position()
before_auto = json.loads(watch_file.read_text(encoding="utf-8"))["videos"][key_video]["position_ms"]
win._autosave_playback()
after_auto = json.loads(watch_file.read_text(encoding="utf-8"))["videos"][key_video]["position_ms"]
check(
    "autosave snapshots and writes active player",
    abs(after_auto - auto_pos) <= 250 and after_auto > before_auto,
    f"before={before_auto} after={after_auto} pos={auto_pos}",
)

# ---------------- 7) 关闭视频标签立即保存进度 ----------------
pid3 = list(win._players.keys())[-1]
pump(140)
close_pos = view3.player.position()
win._close_player_tab(pid3, return_to_tool=False)
pump(80)
after_close = json.loads(watch_file.read_text(encoding="utf-8"))["videos"][key_video]["position_ms"]
check(
    "closing video saves current progress",
    abs(after_close - close_pos) <= 250 and after_close >= before_auto,
    f"close_pos={close_pos} disk={after_close}",
)

# ---------------- 8) 设置开关：自动跳转到上次播放进度 ----------------
settings = win.settings_view
win.cfg.player_resume_last = True
settings.reload()
pump(40)
check("settings checkbox exists and default checked", settings.player_resume_last.isChecked() and settings.player_resume_last.text() == "自动跳转到上次播放进度", settings.player_resume_last.text())
settings.player_resume_last.setChecked(False)
check("settings toggle marks unsaved", settings.has_unsaved_changes())
settings.save()
pump(60)
config_file = Path(os.environ["MINXI_CONFIG"])
saved_cfg = json.loads(config_file.read_text(encoding="utf-8")) if config_file.is_file() else {}
check(
    "settings toggle saved to config",
    win.cfg.player_resume_last is False and saved_cfg.get("player_resume_last") is False,
    str(saved_cfg.get("player_resume_last")),
)

# 关闭续播后打开同一视频：从头开始（不跳转上次位置）
win._on_tool("warehouse")
pump(80)
win._play_warehouse_work("tv:Show")
pump(240)
view4 = list(win._players.values())[-1]
check(
    "disabled auto-resume starts from beginning",
    view4._pending_resume_ms == 0
    and view4._resume_applied
    and view4.player.position() < 1200,
    f"pending={view4._pending_resume_ms} applied={view4._resume_applied} pos={view4.player.position()}",
)
view4.play_pause()
pump(120)
settings = win.settings_view
settings.reload()
settings.player_resume_last.setChecked(True)
settings.save()
pump(60)
check("settings toggle restored", win.cfg.player_resume_last is True)

# ---------------- 9) 持久化后重新加载 ----------------
win._flush_watch()
reloaded = watch_mod.WatchStore(watch_file)
check(
    "watch persisted across reload",
    reloaded.work_last("tv:Show")["episode_label"] == "第01话"
    and reloaded.video_position(work_dir / "Show - 01.mkv") > 0
    and len(reloaded.history()) == 1,
    str(reloaded.work_last("tv:Show")),
)
check("history entry title kept", reloaded.history()[0]["title"] == "测试番剧")

# ---------------- 10) 关闭整个软件前保存所有视频进度 ----------------
win._on_tool("warehouse")
pump(80)
win._play_warehouse_work("tv:Show")
pump(260)
view5 = list(win._players.values())[-1]
for _ in range(30):
    if view5.player.position() >= 900:
        break
    pump(40)
exit_pos = view5.player.position()
win.close()
pump(100)
after_exit = json.loads(watch_file.read_text(encoding="utf-8"))["videos"][key_video]["position_ms"]
check(
    "closing app saves playing video progress",
    abs(after_exit - exit_pos) <= 300 and after_exit > 0,
    f"exit_pos={exit_pos} disk={after_exit}",
)

print("FAILURES:", errors)
raise SystemExit(1 if errors else 0)
