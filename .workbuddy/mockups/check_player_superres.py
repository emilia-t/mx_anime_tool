"""离屏自检：内置播放器超分辨率（HUD 切换 / 设置页 / 持久化 / 字幕与播放不受影响）。

默认在支持 OpenGL 的平台验证着色器后端；设置 QT_QPA_PLATFORM=offscreen 或
MINXI_SR_RENDERER=software 时验证 CPU 回退后端。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="mx_player_sr_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import QEventLoop, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import superres  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402
from minxi.gui.player_view import PlayerView  # noqa: E402

MEDIA = ROOT / ".workbuddy" / "mockups" / "playercheck"
SHOTS = ROOT / ".workbuddy" / "mockups"


def pump(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


app = QApplication.instance() or QApplication(sys.argv[:1])
theme.apply_theme(app, "dark")
win = MainWindow()
win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
win.resize(1440, 900)
win.show()
pump(120)

errors: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + (f" :: {detail}" if detail else ""))
    if not cond:
        errors.append(name)


platform = app.platformName().lower()
force_software = os.environ.get("MINXI_SR_RENDERER", "").lower() == "software"
expect_gl = platform not in ("offscreen", "minimal", "vnc") and not force_software

win._on_tool("warehouse")
pump(80)
work = {
    "id": "tv:demo",
    "title": "demo",
    "category": "tv",
    "path": str(MEDIA),
    "resources": [
        {
            "kind": "video",
            "type": "episode",
            "rel": "demo.mkv",
            "name": "demo.mkv",
            "episode": 1,
            "season": None,
        }
    ],
}
win.warehouse_view._library = {"works": [work]}
win.warehouse_view._work_by_id = {"tv:demo": work}
win._play_warehouse_work("tv:demo")
pump(800)
view = win._players.get("player-1")
check("player tab opened", view is not None and win.stack.currentWidget() is view)
assert view is not None
surface = view.video.sr_surface
check("sr surface exists", surface is not None)
assert surface is not None

# ---- 1) 默认关闭：普通画面 ----
check("default mode off", view._sr_mode == "off" and not view._sr_active)
check("sr button default", view.sr_btn.text() == "超分" and not bool(view.sr_btn.property("active")))
check("video item visible when off", view.video.video_item.isVisible() and not surface.isVisible())
check("info no sr tag when off", "超分" not in view.info_label.text(), view.info_label.text())
check("surface geometry follows video", surface.geometry() == view.video.viewport().rect(), f"{surface.geometry()} {view.video.viewport().rect()}")
check("default backend matches platform", surface.is_gl_backend() == expect_gl, surface.backend_name())
check("video size detected", view._video_size == (320, 180), str(view._video_size))

# ---- 2) HUD 超分菜单 ----
view.sr_btn.click()
pump(120)
menu = view.sr_menu
check("sr menu opens", menu.isVisible() and view._popup_kind == "sr")
check("sr menu labels", menu.item_labels() == ["禁用", "效率", "画质"], str(menu.item_labels()))
check("sr menu current off", bool(menu._buttons[0].property("current")))
mg = menu.geometry()
vp = view.video.viewport()
check(
    "sr menu inside video above bottom hud",
    mg.left() >= 0 and mg.right() <= vp.width() and mg.top() >= 0
    and mg.bottom() <= view.bottom_hud.geometry().top() - 4,
    f"{mg} vp={vp.size()} bottom={view.bottom_hud.geometry()}",
)
win.grab().save(str(SHOTS / "player_sr_menu.png"))

# 选择「画质」
QTest.mouseClick(menu._buttons[2], Qt.MouseButton.LeftButton)
pump(700)
check("sr menu closes after choose", not menu.isVisible() and view._popup_kind == "")
check("quality mode active", view._sr_mode == "quality" and view._sr_active and view._use_sink)
check("quality button state", view.sr_btn.text() == "超分·画质" and bool(view.sr_btn.property("active")), view.sr_btn.text())
check("quality tooltip", "画质" in view.sr_btn.toolTip() and surface.backend_name() in view.sr_btn.toolTip(), view.sr_btn.toolTip())
check("surface visible / item hidden", surface.isVisible() and not view.video.video_item.isVisible())
check("quality backend", surface.is_gl_backend() == expect_gl, surface.backend_name())
check("config persisted quality", json.loads((tmp / "config.json").read_text(encoding="utf-8"))["player_super_resolution"] == "quality")
check("frames flow through sink", view._sr_frames_received > 0, str(view._sr_frames_received))
check("surface painted frames", surface.frames_painted() > 0, str(surface.frames_painted()))
if expect_gl and surface._gl_widget is not None:
    glw = surface._gl_widget
    check("gl shader programs compiled", glw._ready and not glw._failed and len(glw._programs) == 6, f"progs={len(glw._programs)}")
    check("gl uploaded frames", glw.frames_uploaded > 0, str(glw.frames_uploaded))
check("info shows resolution + sr", "320×180" in view.info_label.text() and "超分·画质" in view.info_label.text(), view.info_label.text())
check("playback continues in quality", view._play_state == "playing" and view.player.position() > 100, f"{view._play_state} {view.player.position()}")

# 暂停到第一句字幕：超分画面在底层，字幕仍叠加显示
view.player.pause()
pump(120)
view._seek_to(700)
pump(200)
check("paused with quality stays paused", view._play_state == "paused")
check("subtitle still overlays sr", view.video.overlay._text == "测试字幕第一句", repr(view.video.overlay._text))
img = surface.grab().toImage()
colors = {
    img.pixelColor(x, y).name()
    for x, y in (
        (img.width() // 5, img.height() // 2),
        (img.width() // 2, img.height() // 5),
        (img.width() * 3 // 4, img.height() // 3),
    )
}
check("sr surface shows real frame (not black)", not img.isNull() and any(c not in ("#000000", "#000000ff") for c in colors), str(colors))
win.grab().save(str(SHOTS / "player_sr_quality.png"))
view.video.grab().save(str(SHOTS / "player_sr_quality_canvas.png"))

# 暂停时切到效率 / 再切关闭都正常出帧
view.sr_btn.click()
pump(100)
QTest.mouseClick(view.sr_menu._buttons[1], Qt.MouseButton.LeftButton)
pump(450)
check("efficiency mode active", view._sr_mode == "efficiency" and view._sr_active and view.sr_btn.text() == "超分·效率", view.sr_btn.text())
check("efficiency keeps playing paused state", view._play_state == "paused")
check("efficiency config persisted", json.loads((tmp / "config.json").read_text(encoding="utf-8"))["player_super_resolution"] == "efficiency")
check("efficiency painted while paused", surface.frames_painted() > 0)
win.grab().save(str(SHOTS / "player_sr_efficiency.png"))

view.sr_btn.click()
pump(100)
check("sr menu marks efficiency current", bool(view.sr_menu._buttons[1].property("current")))
QTest.mouseClick(view.sr_menu._buttons[0], Qt.MouseButton.LeftButton)
pump(350)
check("off after choose", view._sr_mode == "off" and not view._sr_active and not view._use_sink)
check("off restores video item", view.video.video_item.isVisible() and not surface.isVisible())
check("off button reset", view.sr_btn.text() == "超分" and not bool(view.sr_btn.property("active")))
check("off info clears sr tag", "超分" not in view.info_label.text(), view.info_label.text())
check("off config persisted", json.loads((tmp / "config.json").read_text(encoding="utf-8"))["player_super_resolution"] == "off")
view.player.play()
pump(320)
check("playback resumes after off", view._play_state == "playing" and view.player.position() > 700, f"{view._play_state} {view.player.position()}")

# ---- 3) 设置页：超分辨率下拉框与立即生效 ----
win._on_tool("settings")
pump(120)
sv = win.settings_view
combo = sv.player_super_resolution
labels = [combo.itemText(i) for i in range(combo.count())]
check("settings combo options", labels == ["禁用", "效率", "画质"], str(labels))
check("settings combo default", combo.currentData() == "off", str(combo.currentData()))
combo.setCurrentIndex(combo.findData("quality"))
check("settings detects unsaved sr", sv.has_unsaved_changes())
sv.reload()
check("settings reload resets sr", combo.currentData() == "off")
combo.setCurrentIndex(combo.findData("quality"))
sv.save()
pump(500)
check("settings save persists quality", config_mod.Config.load().player_super_resolution == "quality")
check("settings applies to open player", view._sr_mode == "quality" and view._sr_active and view.sr_btn.text() == "超分·画质", view.sr_btn.text())
check("player uses sink after settings", view._use_sink and not surface.isHidden() and view._sr_active)
combo.setCurrentIndex(combo.findData("efficiency"))
check("settings autosave on leave", sv.autosave_on_leave())
pump(350)
check("autosave applies efficiency", view._sr_mode == "efficiency" and view._sr_active and view.sr_btn.text() == "超分·效率")

# ---- 4) 配置持久化：新播放页启动即按保存的模式走超分 ----
cfg2 = config_mod.Config.load()
view2 = PlayerView(ConsoleWidget(), cfg2)
view2.resize(900, 560)
view2.show()
pump(150)
check("new player starts with saved sr mode", view2._sr_mode == "efficiency" and view2._sr_active and view2._use_sink)
assert view2.open_video(MEDIA / "demo.mp4")
pump(500)
check("new player receives sr frames", view2._sr_frames_received > 0 and view2.video.sr_surface is not None and view2.video.sr_surface.frames_painted() > 0, f"recv={view2._sr_frames_received}")
check("new player surface visible", view2.video.sr_surface is not None and view2.video.sr_surface.isVisible())
view2.shutdown()
view2.close()
pump(100)

# ---- 5) 恢复关闭，收尾 ----
win._on_tool("settings")
pump(80)
sv.player_super_resolution.setCurrentIndex(sv.player_super_resolution.findData("off"))
sv.save()
pump(200)
check("final off applied", view._sr_mode == "off" and not view._sr_active)
win.close()
pump(100)

if errors:
    print(f"FAILED {len(errors)}: {errors}")
    raise SystemExit(1)
print("ALL PLAYER SUPER-RESOLUTION CHECKS PASSED")
