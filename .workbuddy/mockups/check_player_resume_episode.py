"""离屏自检：播放器设置「自动跳转至上次播放集数」复选框、保存与播放行为。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="mx_resume_episode_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import library as library_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

MEDIA = ROOT / ".workbuddy" / "mockups" / "playercheck"
SHOTS = ROOT / ".workbuddy" / "mockups"
work_dir = tmp / "Show"
work_dir.mkdir(parents=True)
shutil.copyfile(MEDIA / "demo.mkv", work_dir / "Show - 01.mkv")
shutil.copyfile(MEDIA / "demo.ass", work_dir / "Show - 01.ass")
shutil.copyfile(MEDIA / "clip.mp4", work_dir / "Show - 02.mp4")
shutil.copyfile(MEDIA / "clip.srt", work_dir / "Show - 02.srt")
EP1 = work_dir / "Show - 01.mkv"
EP2 = work_dir / "Show - 02.mp4"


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


resources = [make_resource(EP1.name, 1, "01"), make_resource(EP2.name, 2, "02")]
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
index_path = tmp / "index.json"
library_mod.save_index(
    {"version": 1, "works": [work], "built_at": "2026-12-20", "build_mode": "local"},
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


def latest_player():
    return list(win._players.values())[-1]


def close_latest() -> None:
    pid = list(win._players.keys())[-1]
    win._close_player_tab(pid, return_to_tool=False)
    pump(120)


win.cfg.library_index_path = str(index_path)

# ---------------- 1) 设置页：默认勾选、标签文字、两行排布 ----------------
win._on_tool("settings")
pump(160)
settings = win.settings_view
check(
    "config default player_resume_episode is True",
    getattr(win.cfg, "player_resume_episode", None) is True,
    str(getattr(win.cfg, "player_resume_episode", None)),
)
check(
    "new checkbox label exact",
    settings.player_resume_episode.text() == "自动跳转至上次播放集数",
    settings.player_resume_episode.text(),
)
check("new checkbox checked by default", settings.player_resume_episode.isChecked())
check(
    "progress checkbox label updated and still checked",
    settings.player_resume_last.isChecked()
    and settings.player_resume_last.text() == "自动跳转到上次播放进度",
)
check(
    "two checkboxes stacked on separate rows",
    settings.player_resume_episode.y() - settings.player_resume_last.y() >= 24,
    f"y={settings.player_resume_last.y()}, {settings.player_resume_episode.y()}",
)
check(
    "checkboxes are left aligned with same origin",
    settings.player_resume_last.x() == settings.player_resume_episode.x(),
    f"x={settings.player_resume_last.x()}, {settings.player_resume_episode.x()}",
)
check(
    "checkboxes keep natural label width (not stretched full row)",
    settings.player_resume_last.width() <= settings.player_resume_last.sizeHint().width() + 1
    and settings.player_resume_episode.width()
    <= settings.player_resume_episode.sizeHint().width() + 1,
    f"widths={settings.player_resume_last.width()}/"
    f"{settings.player_resume_last.sizeHint().width()}, "
    f"{settings.player_resume_episode.width()}/"
    f"{settings.player_resume_episode.sizeHint().width()}",
)
scroll = settings.layout().itemAt(0).widget()
# 长临时路径会让路径说明 QLabel 撑宽横向滚动区（与本次设置无关），
# 这里直接验证两个勾选框的完整文字宽度能放进可视区，不会截断。
check(
    "both checkbox labels fit settings viewport width",
    max(
        settings.player_resume_last.sizeHint().width(),
        settings.player_resume_episode.sizeHint().width(),
    )
    + 8
    <= scroll.viewport().width(),
    f"last={settings.player_resume_last.sizeHint().width()} "
    f"episode={settings.player_resume_episode.sizeHint().width()} "
    f"viewport={scroll.viewport().width()}",
)
hint = settings.findChildren(type(settings.status))
check(
    "settings hint documents both toggles",
    any("取消后每次都从第 1 集开始播放" in label.text() for label in hint),
)
# 滚到播放器设置截图（暗 / 浅）
scroll.ensureWidgetVisible(settings.player_resume_episode, 40, 120)
pump(120)
win.grab().save(str(SHOTS / "settings_player_resume_dark.png"))
win.set_ui_mode("light")
pump(160)
scroll.ensureWidgetVisible(settings.player_resume_episode, 40, 120)
pump(100)
win.grab().save(str(SHOTS / "settings_player_resume_light.png"))
win.set_ui_mode("dark")
pump(160)

# ---------------- 2) 默认开启：播放第 2 集后，「立即播放」续播第 2 集 ----------------
win._on_tool("warehouse")
pump(120)
win._play_warehouse_work("tv:Show")
pump(350)
view1 = latest_player()
check(
    "first play starts from episode 1",
    view1._video_path is not None
    and os.path.normcase(str(view1._video_path)) == os.path.normcase(str(EP1)),
    str(view1._video_path),
)
check("player has two episodes", len(view1._episodes) == 2, str(len(view1._episodes)))
ok = view1.jump_to_index(1)
pump(350)
check(
    "jump to episode 2",
    ok
    and view1._video_path is not None
    and os.path.normcase(str(view1._video_path)) == os.path.normcase(str(EP2)),
    str(view1._video_path),
)
pump(180)
last = win.watch.work_last("tv:Show")
check(
    "last played episode recorded as episode 2",
    bool(last) and last.get("episode_label") == "第02话",
    str(last),
)
close_latest()
win._on_tool("warehouse")
pump(100)
win._play_warehouse_work("tv:Show")
pump(300)
view2 = latest_player()
check(
    "enabled auto-jumps to last played episode 2",
    view2._video_path is not None
    and os.path.normcase(str(view2._video_path)) == os.path.normcase(str(EP2)),
    str(view2._video_path),
)
check("resume-episode enabled helper", win._resume_last_episode_enabled() is True)
view2.play_pause()
pump(120)
close_latest()

# ---------------- 3) 取消勾选并保存：立即播放回到第 1 集 ----------------
win._on_tool("settings")
pump(100)
settings = win.settings_view
settings.reload()
settings.player_resume_episode.setChecked(False)
pump(40)
check("unchecking marks unsaved", settings.has_unsaved_changes())
settings.save_btn.click()
pump(120)
config_file = Path(os.environ["MINXI_CONFIG"])
saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
check(
    "unchecked saved to config.json",
    win.cfg.player_resume_episode is False
    and saved_cfg.get("player_resume_episode") is False,
    str(saved_cfg.get("player_resume_episode")),
)
check(
    "other resume toggle unchanged",
    win.cfg.player_resume_last is True and saved_cfg.get("player_resume_last") is True,
)
check("no unsaved changes after save", not settings.has_unsaved_changes())
settings.reload()
check("reload reflects unchecked state", not settings.player_resume_episode.isChecked())
scroll.ensureWidgetVisible(settings.player_resume_episode, 40, 120)
pump(100)
win.grab().save(str(SHOTS / "settings_player_resume_off_dark.png"))

win._on_tool("warehouse")
pump(100)
check(
    "last episode record still episode 2 before replay",
    win.watch.work_last("tv:Show")["episode_label"] == "第02话",
)
win._play_warehouse_work("tv:Show")
pump(320)
view3 = latest_player()
check(
    "disabled auto-jump opens episode 1 even with last=episode 2",
    view3._video_path is not None
    and os.path.normcase(str(view3._video_path)) == os.path.normcase(str(EP1))
    and view3._episode_index == 0,
    f"path={view3._video_path} idx={view3._episode_index} last={win.watch.work_last('tv:Show')}",
)
check("resume-episode helper now false", win._resume_last_episode_enabled() is False)
view3.play_pause()
pump(120)
close_latest()

# 关闭自动跳转集数时：观看历史卡片是明确点选某一集，仍播放所点那一集
win._on_tool("warehouse")
pump(120)
cards = win.warehouse_view.cards
check("history chip exists", cards.history_count() == 1, str(cards.history_count()))
if cards._history_chips:
    chip = cards._history_chips[0]
    chip.clicked.emit(chip.work_id, str(EP2))
    pump(320)
    view4 = latest_player()
    check(
        "history card still opens the explicitly chosen episode 2",
        view4._video_path is not None
        and os.path.normcase(str(view4._video_path)) == os.path.normcase(str(EP2)),
        str(view4._video_path),
    )
    view4.play_pause()
    pump(100)

# ---------------- 4) 重新勾选后离开设置页自动保存并生效 ----------------
win._on_tool("settings")
pump(100)
settings = win.settings_view
settings.reload()
settings.player_resume_episode.setChecked(True)
pump(40)
check("re-check marks unsaved", settings.has_unsaved_changes())
win._on_tool("warehouse")
pump(140)
saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
check(
    "autosave on leaving settings persists checked state",
    win.cfg.player_resume_episode is True
    and saved_cfg.get("player_resume_episode") is True,
    str(saved_cfg.get("player_resume_episode")),
)
win._play_warehouse_work("tv:Show")
pump(320)
view5 = latest_player()
check(
    "re-enabled auto-jumps to last played episode 2",
    view5._video_path is not None
    and os.path.normcase(str(view5._video_path)) == os.path.normcase(str(EP2)),
    str(view5._video_path),
)
view5.play_pause()
pump(100)

# ---------------- 5) 老配置文件缺字段时默认开启 ----------------
from minxi.core import config as config_mod  # noqa: E402

legacy = tmp / "legacy_config.json"
legacy_data = json.loads(config_file.read_text(encoding="utf-8"))
legacy_data.pop("player_resume_episode", None)
legacy.write_text(json.dumps(legacy_data, ensure_ascii=False), encoding="utf-8")
old_cfg_path = os.environ.get("MINXI_CONFIG")
os.environ["MINXI_CONFIG"] = str(legacy)
try:
    legacy_cfg = config_mod.Config.load()
finally:
    if old_cfg_path is not None:
        os.environ["MINXI_CONFIG"] = old_cfg_path
check(
    "legacy config defaults resume episode to True",
    legacy_cfg.player_resume_episode is True,
    str(legacy_cfg.player_resume_episode),
)

print("FAILURES:", errors)
win.close()
pump(100)
raise SystemExit(1 if errors else 0)
