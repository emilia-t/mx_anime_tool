"""离屏自检：播放器设置「保存历史播放记录 / 最大保存数量」与动漫仓库去标题。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="mx_history_settings_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QTimer, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from minxi.core import watch as watch_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

SHOTS = ROOT / ".workbuddy" / "mockups"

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


# ---------------- 1) 设置页控件默认值 ----------------
win._on_tool("settings")
pump(160)
settings = win.settings_view
check("config default player_save_history is True", win.cfg.player_save_history is True)
check("config default player_history_limit is 100", win.cfg.player_history_limit == 100)
check(
    "history checkbox label exact",
    settings.player_save_history.text() == "保存历史播放记录",
    settings.player_save_history.text(),
)
check("history checkbox checked by default", settings.player_save_history.isChecked())
check("history limit default 100", settings.player_history_limit.value() == 100)
check(
    "history limit range 1..9999",
    settings.player_history_limit.minimum() == 1
    and settings.player_history_limit.maximum() == 9999,
    f"{settings.player_history_limit.minimum()}..{settings.player_history_limit.maximum()}",
)
check("history limit suffix 条", settings.player_history_limit.suffix() == " 条")
check("history limit enabled by default", settings.player_history_limit.isEnabled())
check(
    "three checkboxes on separate rows, left aligned",
    settings.player_resume_episode.y() - settings.player_resume_last.y() >= 24
    and settings.player_save_history.y() - settings.player_resume_episode.y() >= 24
    and settings.player_resume_last.x()
    == settings.player_resume_episode.x()
    == settings.player_save_history.x(),
    f"y={settings.player_resume_last.y()},"
    f"{settings.player_resume_episode.y()},"
    f"{settings.player_save_history.y()} "
    f"x={settings.player_resume_last.x()},"
    f"{settings.player_resume_episode.x()},"
    f"{settings.player_save_history.x()}",
)
check(
    "checkboxes keep natural width",
    settings.player_save_history.width()
    <= settings.player_save_history.sizeHint().width() + 1,
    f"{settings.player_save_history.width()}/{settings.player_save_history.sizeHint().width()}",
)
label_ok = False
for lbl in settings.findChildren(QLabel):
    if lbl.text() == "最大保存数量":
        label_ok = (
            lbl.parent() is not None
            and settings.player_history_limit.y() >= settings.player_save_history.y()
        )
        break
check("最大保存数量 label present and below checkboxes", label_ok)
check(
    "has_unsaved_changes false right after reload",
    not settings.has_unsaved_changes(),
)

# 截图（暗 / 浅）
scroll = settings.layout().itemAt(0).widget()
scroll.ensureWidgetVisible(settings.player_history_limit, 40, 100)
pump(120)
win.grab().save(str(SHOTS / "settings_player_history_dark.png"))
win.set_ui_mode("light")
pump(160)
scroll.ensureWidgetVisible(settings.player_history_limit, 40, 100)
pump(100)
win.grab().save(str(SHOTS / "settings_player_history_light.png"))
win.set_ui_mode("dark")
pump(160)

# ---------------- 2) 取消勾选 → 输入框置灰、标记未保存并保存 ----------------
settings.player_save_history.setChecked(False)
pump(50)
check("unchecking disables history limit spinbox", not settings.player_history_limit.isEnabled())
check("unchecking marks unsaved", settings.has_unsaved_changes())
settings.save_btn.click()
pump(120)
config_file = Path(os.environ["MINXI_CONFIG"])
saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
check(
    "unchecked saved to config.json",
    win.cfg.player_save_history is False
    and saved_cfg.get("player_save_history") is False,
    str(saved_cfg.get("player_save_history")),
)
check(
    "watch store save_history updated immediately",
    win.watch.save_history is False,
)
check(
    "history limit still 100 persisted",
    saved_cfg.get("player_history_limit") == 100,
    str(saved_cfg.get("player_history_limit")),
)
check("no unsaved changes after save", not settings.has_unsaved_changes())
settings.reload()
check("reload reflects unchecked state", not settings.player_save_history.isChecked())
check("reload keeps spinbox disabled", not settings.player_history_limit.isEnabled())

# ---------------- 3) 不保存历史时：新观看不进历史，进度照常记录 ----------------
win.watch.record_episode("tv:A", "作品 A", "D:/anime/A/01.mkv", "第01话", when=1.0)
win.watch.update_progress("D:/anime/A/01.mkv", 42_000, 1_440_000, when=2.0)
check("history stays empty when save_history off", win.watch.history() == [])
check("video progress still recorded", win.watch.video_position("D:/anime/A/01.mkv") == 42_000)
check("work last episode still recorded", win.watch.work_last("tv:A")["episode_label"] == "第01话")

win._on_tool("warehouse")
pump(180)
cards = win.warehouse_view.cards
check("warehouse history hint shown when no history", cards.history_hint.isVisible())
check(
    "warehouse hint explains history saving is off",
    "已关闭「保存历史播放记录」" in cards.history_hint.text(),
    cards.history_hint.text(),
)

# ---------------- 4) 动漫仓库顶部标题与说明已移除 ----------------
check(
    "warehouse cards page has no 动漫仓库 title label",
    not any(lbl.text() == "动漫仓库" for lbl in cards.findChildren(QLabel)),
)
check(
    "warehouse cards page has no 以封面 description label",
    not any("以封面和资源" in lbl.text() for lbl in cards.findChildren(QLabel)),
)
check(
    "filter row is first item in cards layout",
    cards.layout().itemAt(0).layout() is not None
    and cards.filter_bar.isVisible()
    and cards.history_bar.y() < cards.scroll.y(),
    f"filter_bar y={cards.filter_bar.y()} history y={cards.history_bar.y()}",
)
win.grab().save(str(SHOTS / "warehouse_no_header_dark.png"))

# ---------------- 5) 重新勾选 + 改最大保存数量 → 裁剪并持久化 ----------------
win._on_tool("settings")
pump(140)
settings = win.settings_view
settings.reload()
check("reload reflects off state again", not settings.player_save_history.isChecked())
settings.player_save_history.setChecked(True)
pump(40)
check("rechecking enables spinbox", settings.player_history_limit.isEnabled())
settings.player_history_limit.setValue(2)
pump(40)
check("changing limit marks unsaved", settings.has_unsaved_changes())
settings.save_btn.click()
pump(140)
saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
check(
    "saved save_history true / limit 2",
    saved_cfg.get("player_save_history") is True and saved_cfg.get("player_history_limit") == 2,
    f"{saved_cfg.get('player_save_history')}/{saved_cfg.get('player_history_limit')}",
)
check(
    "watch store configured with limit 2",
    win.watch.save_history is True and win.watch.history_limit == 2,
)
for index in range(4):
    win.watch.record_episode(
        f"tv:{index}", f"作品 {index}", f"D:/anime/W{index}/01.mkv", "第01话", when=10 + index
    )
check(
    "history trimmed to 2 by new limit",
    [e["work_id"] for e in win.watch.history()] == ["tv:3", "tv:2"],
    str([e["work_id"] for e in win.watch.history()]),
)
win.watch.flush()
on_disk = json.loads((Path(os.environ["APPDATA"]) / "minxi" / "watch.json").read_text(encoding="utf-8"))
check("watch.json history trimmed to 2 on disk", len(on_disk.get("history", [])) == 2)

# 再调小上限后立即生效（2 → 1），并即时刷新观看历史条
win._on_tool("settings")
pump(120)
settings = win.settings_view
settings.player_history_limit.setValue(1)
pump(40)
check("limit change from 2 to 1 marks unsaved", settings.has_unsaved_changes())
win._on_tool("warehouse")  # 离开设置页自动保存
pump(160)
saved_cfg = json.loads(config_file.read_text(encoding="utf-8"))
check("autosave on leave persists limit 1", saved_cfg.get("player_history_limit") == 1)
check("watch history trimmed to 1 immediately", len(win.watch.history()) == 1)
check(
    "warehouse history bar refreshed to 1 chip",
    cards.history_count() == 1,
    str(cards.history_count()),
)

# ---------------- 6) 老配置缺字段时默认值 ----------------
legacy = tmp / "legacy_config.json"
legacy_data = json.loads(config_file.read_text(encoding="utf-8"))
legacy_data.pop("player_save_history", None)
legacy_data.pop("player_history_limit", None)
legacy.write_text(json.dumps(legacy_data, ensure_ascii=False), encoding="utf-8")
old_path = os.environ.get("MINXI_CONFIG")
os.environ["MINXI_CONFIG"] = str(legacy)
try:
    from minxi.core import config as config_mod

    legacy_cfg = config_mod.Config.load()
finally:
    if old_path is not None:
        os.environ["MINXI_CONFIG"] = old_path
check(
    "legacy config defaults save_history True / limit 100",
    legacy_cfg.player_save_history is True and legacy_cfg.player_history_limit == 100,
    f"{legacy_cfg.player_save_history}/{legacy_cfg.player_history_limit}",
)

print("FAILURES:", errors)
win.close()
pump(120)
raise SystemExit(1 if errors else 0)
