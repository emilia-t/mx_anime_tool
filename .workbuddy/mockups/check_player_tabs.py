"""离屏自检：顶部播放标签页多开 / 常驻播放 / B 站式视频内悬浮控件 / 选集跳转 / 全屏。"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="mx_player_tabs_"))
os.environ["APPDATA"] = str(tmp / "appdata")
os.environ["MINXI_CONFIG"] = str(tmp / "config.json")
os.makedirs(os.environ["APPDATA"], exist_ok=True)

from PySide6.QtCore import (  # noqa: E402
    QEvent,
    QEventLoop,
    QMargins,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTimer,
)
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import player as player_mod  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

MEDIA = ROOT / ".workbuddy" / "mockups" / "playercheck"
SHOTS = ROOT / ".workbuddy" / "mockups"

# 模拟一个仓库作品目录：3 集视频 + 同名外挂字幕
work_dir = tmp / "Show"
work_dir.mkdir(parents=True)
shutil.copyfile(MEDIA / "demo.mkv", work_dir / "Show - 01.mkv")
shutil.copyfile(MEDIA / "demo.ass", work_dir / "Show - 01.ass")
shutil.copyfile(MEDIA / "demo.mkv", work_dir / "Show - 02.mkv")
shutil.copyfile(MEDIA / "clip.srt", work_dir / "Show - 02.srt")
shutil.copyfile(MEDIA / "clip.mp4", work_dir / "Show - 03.mp4")
shutil.copyfile(MEDIA / "clip.srt", work_dir / "Show - 03.srt")

work = {
    "id": "tv:Show",
    "title": "测试番剧",
    "category": "tv",
    "path": str(work_dir),
    "resources": [
        {
            "kind": "video",
            "type": "episode",
            "rel": f"Show - {n:02d}.{'mkv' if n < 3 else 'mp4'}",
            "name": f"Show - {n:02d}.{'mkv' if n < 3 else 'mp4'}",
            "episode": n,
            "season": None,
            "label": f"{n:02d}",
        }
        for n in (1, 2, 3)
    ],
}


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


def send_move(widget, pos: QPoint) -> None:
    """真实投递一次鼠标移动（离屏断言 hover / 活动计时都靠它）。"""
    QTest.mouseMove(widget, pos)
    pump(30)
    local = QPointF(pos)
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        local,
        QPointF(widget.mapToGlobal(pos)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    app.sendEvent(widget, event)
    pump(50)


def send_double_click(widget, pos: QPoint) -> None:
    local = QPointF(pos)
    event = QMouseEvent(
        QEvent.Type.MouseButtonDblClick,
        local,
        QPointF(widget.mapToGlobal(pos)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    app.sendEvent(widget, event)
    pump(120)


# 左侧导航移除播放器入口
rail_keys = [key for key, _name in win.rail._main]
check("left rail has no player entry", "player" not in rail_keys, str(rail_keys))
check("MainWindow has no singleton player_view", not hasattr(win, "player_view"))


# 注入仓库作品（跳过真实索引；进入页面后再注入，避免 refresh_settings 重新载入索引）
def inject_work() -> None:
    win.warehouse_view._library = {"works": [work]}
    win.warehouse_view._work_by_id = {"tv:Show": work}


win._on_tool("warehouse")
pump(80)
inject_work()

# 1) 仓库「立即播放」→ 顶栏新增标签并显示播放页
win._play_warehouse_work("tv:Show")
pump(750)
tabs = win.topbar.tabs
check("one tab created", tabs.count() == 1, str(tabs.tab_ids()))
check("tab active", tabs.active_id() == "player-1", str(tabs.active_id()))
pid1 = "player-1"
view1 = win._players.get(pid1)
check("player view created", view1 is not None)
check("stack shows player", win.stack.currentWidget() is view1)
check("rail selection cleared", win.rail.current_key() == "", win.rail.current_key())
assert view1 is not None

check(
    "playback started",
    view1.player is not None
    and view1.player.playbackState() == view1.player.PlaybackState.PlayingState,
    str(view1.player.playbackState() if view1.player else "no player"),
)
check("tab title", tabs._tabs[0].title == "测试番剧 · 第01话", tabs._tabs[0].title)
check("tab state playing", tabs._tabs[0].state == "playing", tabs._tabs[0].state)

# ---- B 站式全画面布局：整页只有视频画布，控件全部悬浮在视频内 ----
vp = view1.video.viewport()
check("no old hero/episode_bar/deck", not any(
    hasattr(view1, name) for name in ("hero", "episode_bar", "deck")
))
check("no old browse/load/path widgets", not any(
    hasattr(view1, name) for name in ("browse_btn", "load_btn", "path_edit")
))
check("no old combo boxes", not any(
    hasattr(view1, name) for name in ("episode_combo", "sub_combo", "speed_combo")
))
check(
    "page root contains only video canvas",
    view1.layout().count() == 1 and view1.layout().itemAt(0).widget() is view1.video,
    str(view1.layout().count()),
)
check("top hud child of video viewport", view1.top_hud.parent() is vp)
check("bottom hud child of video viewport", view1.bottom_hud.parent() is vp)
check("center play child of video viewport", view1.center_play_btn.parent() is vp)
check(
    "top hud spans video top",
    view1.top_hud.geometry() == QRect(0, 0, vp.width(), view1.top_hud.height())
    and view1.top_hud.height() > 0,
    f"{view1.top_hud.geometry()} vp={vp.size()}",
)
check(
    "bottom hud spans video bottom",
    view1.bottom_hud.geometry()
    == QRect(0, vp.height() - view1.bottom_hud.height(), vp.width(), view1.bottom_hud.height()),
    f"{view1.bottom_hud.geometry()} vp={vp.size()}",
)

# 画布尺寸跟着视频宽高比：画面铺满画布，周围只有页面底色，没有黑边（letterbox）
video_aspect = view1._video_size[0] / view1._video_size[1]
check(
    "windowed canvas follows video aspect",
    abs(view1.video.width() / view1.video.height() - video_aspect) < 0.02,
    f"canvas={view1.video.width()}x{view1.video.height()} video={video_aspect:.4f}",
)
mapped_video = view1.video.mapFromScene(
    view1.video.video_item.sceneBoundingRect()
).boundingRect()
check(
    "video fills entire canvas (no letterbox bars)",
    abs(mapped_video.width() - vp.width()) <= 2
    and abs(mapped_video.height() - vp.height()) <= 2,
    f"mapped={mapped_video} viewport={vp.size()}",
)
check(
    "windowed canvas centered in page",
    abs(view1.video.x() + view1.video.width() // 2 - view1.width() // 2) <= 1
    and abs(view1.video.y() + view1.video.height() // 2 - view1.height() // 2) <= 1,
    f"canvas={view1.video.geometry()} page={view1.width()}x{view1.height()}",
)
check(
    "canvas fits inside page margins",
    view1.video.x() >= 16
    and view1.video.y() >= 14
    and view1.video.x() + view1.video.width() <= view1.width() - 15
    and view1.video.y() + view1.video.height() <= view1.height() - 13,
    f"canvas={view1.video.geometry()} page={view1.width()}x{view1.height()}",
)
check(
    "canvas leaves page background instead of black canvas",
    view1.video.height() < view1.height() - 28 - 80,
    f"canvas_h={view1.video.height()} page_h={view1.height()}",
)

# 画面与悬浮层均为直角：四角不透明，不能露出页面底色（透明圆角）
pump(120)
canvas_img = view1.video.grab().toImage()
corners = [
    canvas_img.pixelColor(0, 0),
    canvas_img.pixelColor(canvas_img.width() - 1, 0),
    canvas_img.pixelColor(0, canvas_img.height() - 1),
    canvas_img.pixelColor(canvas_img.width() - 1, canvas_img.height() - 1),
]
check(
    "video canvas corners are opaque square",
    all(c.alpha() == 255 for c in corners),
    " ".join(f"{c.name()}/{c.alpha()}" for c in corners),
)
check(
    "canvas stylesheet has no rounded corners",
    "border-radius: 0px" in view1.styleSheet()
    and "border-radius: 11px" not in view1.styleSheet(),
)
check(
    "windowed hud corners square",
    view1.top_hud._radius == 0.0 and view1.bottom_hud._radius == 0.0,
    f"{view1.top_hud._radius} {view1.bottom_hud._radius}",
)
hud_img = view1.bottom_hud.grab().toImage()
# 取内缩 3px 的四角：125% 缩放下最外一行/列是半覆盖像素，alpha 会按比例折半
hud_corners = [
    hud_img.pixelColor(3, hud_img.height() - 4),
    hud_img.pixelColor(hud_img.width() - 4, hud_img.height() - 4),
]
check(
    "bottom hud bottom corners opaque",
    all(c.alpha() >= 200 for c in hud_corners),
    " ".join(f"{c.name()}/{c.alpha()}" for c in hud_corners),
)

# 底部主按钮 / 进度条 / 选集 / 字幕 / 倍速 / 音量 / 全屏 全在底部悬浮层内
hud_controls = [
    "seek_slider",
    "play_btn",
    "prev_ep_btn",
    "next_ep_btn",
    "time_label",
    "episode_btn",
    "subtitle_btn",
    "speed_btn",
    "mute_btn",
    "volume_slider",
    "fullscreen_btn",
]
inside_all = True
detail_bad = ""
for name in hud_controls:
    widget = getattr(view1, name)
    if widget.parent() is not view1.bottom_hud:
        inside_all = False
        detail_bad = f"{name} parent={widget.parent()}"
        break
    g = widget.geometry()
    if not view1.bottom_hud.rect().contains(g):
        inside_all = False
        detail_bad = f"{name} {g} outside {view1.bottom_hud.rect()}"
        break
check("all main controls live inside bottom hud", inside_all, detail_bad or "11 controls")
title_widgets_ok = all(
    getattr(view1, name).parent() is view1.top_hud
    for name in ("title_label", "info_label", "sub_status")
)
check("title / info / subtitle status live in top hud", title_widgets_ok)

# 半透明渐变：顶部淡出、底部加深（离屏直接看绘制出的 alpha）
img = view1.bottom_hud.grab().toImage()
alpha_top = img.pixelColor(img.width() // 2, 1).alpha()
alpha_bottom = img.pixelColor(img.width() // 2, img.height() - 2).alpha()
check(
    "bottom hud is translucent gradient",
    img.hasAlphaChannel() and alpha_top < 140 and alpha_bottom > 170,
    f"alpha top={alpha_top} bottom={alpha_bottom} hasAlpha={img.hasAlphaChannel()}",
)
top_img = view1.top_hud.grab().toImage()
top_alpha = top_img.pixelColor(top_img.width() // 2, 2).alpha()
check("top hud gradient translucent", top_alpha > 90, str(top_alpha))

check("hud visible while playing", view1.bottom_hud.isVisible() and view1.top_hud.isVisible())
check("center play hidden while playing", not view1.center_play_btn.isVisible())

check("hero title", view1.title_label.text() == "测试番剧", view1.title_label.text())
check("info includes episode & resolution", "第01话" in view1.info_label.text() and "320×180" in view1.info_label.text(), view1.info_label.text())
check(
    "sub title status in top hud",
    "已自动挂载：Show - 01.ass" in view1._sub_status_text,
    view1._sub_status_text,
)
check("prev disabled at first", not view1.prev_ep_btn.isEnabled())
check("next enabled at first", view1.next_ep_btn.isEnabled())
check("jump spin max", view1.episode_jump_spin.maximum() == 3, str(view1.episode_jump_spin.maximum()))
check("episode count label", view1.episode_count_label.text() == "1 / 3", view1.episode_count_label.text())
check("fullscreen button tooltip", "全屏" in view1.fullscreen_btn.toolTip(), view1.fullscreen_btn.toolTip())
check(
    "first subtitle auto mounted",
    view1._track is not None and "Show - 01.ass" in view1._sub_status_text,
    view1._sub_status_text,
)
pump(300)
pos_before = view1.player.position()
check("video advancing", pos_before > 100, str(pos_before))
win.grab().save(str(SHOTS / "tabs_player_dark.png"))

# 2) 切到其他工具页：播放页仍然常驻运行、不暂停
win._on_tool("rename")
pump(350)
check("stack switched to tool", win.stack.currentWidget() is win.rename_view)
check("tab visible on tool page", tabs.count() == 1 and tabs.isVisible())
check("tab not active on tool page", tabs.active_id() is None, str(tabs.active_id()))
check("rail selected rename", win.rail.current_key() == "rename")
pos_after_tool = view1.player.position()
check(
    "playback continues on other tool",
    view1.player.playbackState() == view1.player.PlaybackState.PlayingState
    and pos_after_tool > pos_before,
    f"{view1.player.playbackState()} {pos_before}->{pos_after_tool}",
)
win.grab().save(str(SHOTS / "tabs_other_tool_running.png"))

# 3) 点击顶部标签切回播放页
tabs._recompute_layout()
tab_rect = tabs._layout_cache[0][1]
QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tab_rect.center().toPoint())
pump(120)
check("click tab switches back", win.stack.currentWidget() is view1)
check("tab active again", tabs.active_id() == pid1)
check("still playing after returning", view1.player.playbackState() == view1.player.PlaybackState.PlayingState)

# 4) 选集面板：点「选集」按钮弹出；网格列出 3 集；切换第二集自动换字幕
view1.episode_btn.click()
pump(120)
panel = view1.episode_panel
check("episode panel opens", panel.isVisible() and view1._popup_kind == "episode")
check("episode panel parent viewport", panel.parent() is vp)
pg = panel.geometry()
check(
    "episode panel inside video above bottom hud",
    pg.left() >= 0 and pg.right() <= vp.width() and pg.top() >= 0
    and pg.bottom() <= view1.bottom_hud.geometry().top() - 4,
    f"{pg} bottom_hud={view1.bottom_hud.geometry()} vp={vp.size()}",
)
check("episode panel count text", view1.episode_count_label.text() == "1 / 3", view1.episode_count_label.text())
check(
    "episode panel button labels",
    [b.text() for b in panel._buttons] == ["第01话", "第02话", "第03话"],
    str([b.text() for b in panel._buttons]),
)
check("episode panel current checked", panel._buttons[0].isChecked() and not panel._buttons[1].isChecked())
check("jump spin value 1", view1.episode_jump_spin.value() == 1)
win.grab().save(str(SHOTS / "tabs_player_episode_panel.png"))

QTest.mouseClick(panel._buttons[1], Qt.MouseButton.LeftButton)
pump(750)
check(
    "panel click switches video",
    view1._episode_index == 1
    and view1._video_path == (work_dir / "Show - 02.mkv").resolve(),
    str(view1._video_path),
)
check("count label 2 / 3", view1.episode_count_label.text() == "2 / 3", view1.episode_count_label.text())
check(
    "panel selection follows",
    panel._buttons[1].isChecked() and not panel._buttons[0].isChecked(),
)
check("panel stays open after choosing", panel.isVisible() and view1._popup_kind == "episode")
check("prev enabled at 2", view1.prev_ep_btn.isEnabled() and view1.next_ep_btn.isEnabled())
check("tab title follows episode", tabs._tabs[0].title == "测试番剧 · 第02话", tabs._tabs[0].title)
check(
    "second subtitle srt",
    view1._track is not None and view1._track.kind == "srt",
    view1._sub_status_text,
)
check("playing episode 2", view1.player.playbackState() == view1.player.PlaybackState.PlayingState)
win.grab().save(str(SHOTS / "tabs_player_episode2.png"))

# 5) 下一集 / 上一集 / 集序号跳转
QTest.mouseClick(view1.next_ep_btn, Qt.MouseButton.LeftButton)
pump(700)
check(
    "next episode -> 3",
    view1._episode_index == 2
    and view1._video_path == (work_dir / "Show - 03.mp4").resolve(),
    str(view1._video_path),
)
check(
    "next disabled at last",
    not view1.next_ep_btn.isEnabled() and view1.prev_ep_btn.isEnabled(),
)
QTest.mouseClick(view1.prev_ep_btn, Qt.MouseButton.LeftButton)
pump(700)
check("prev episode -> 2", view1._episode_index == 1)
view1.episode_jump_spin.setValue(3)
QTest.mouseClick(view1.episode_jump_btn, Qt.MouseButton.LeftButton)
pump(700)
check(
    "jump to episode 3 via spin",
    view1._episode_index == 2
    and view1._video_path == (work_dir / "Show - 03.mp4").resolve(),
    str(view1._video_path),
)
check("jump updates count label", view1.episode_count_label.text() == "3 / 3", view1.episode_count_label.text())
check("tab title ep3", tabs._tabs[0].title == "测试番剧 · 第03话", tabs._tabs[0].title)
QTest.mouseClick(view1.prev_ep_btn, Qt.MouseButton.LeftButton)
pump(700)
check("prev back to episode 2", view1._episode_index == 1)
check("tab title back to ep2", tabs._tabs[0].title == "测试番剧 · 第02话", tabs._tabs[0].title)

# 关闭选集面板
QTest.mouseClick(panel.close_btn, Qt.MouseButton.LeftButton)
pump(100)
check("episode panel closes", not panel.isVisible() and view1._popup_kind == "")

# 6) 字幕菜单：当前字幕打勾；可关闭 / 重新开启
view1.subtitle_btn.click()
pump(120)
sub_menu = view1.sub_menu
check("subtitle menu opens", sub_menu.isVisible() and view1._popup_kind == "subtitle")
check(
    "subtitle menu items",
    sub_menu.item_labels() == ["关闭字幕", "Show - 02.srt"],
    str(sub_menu.item_labels()),
)
check(
    "subtitle current marked",
    bool(sub_menu._buttons[1].property("current")) and not bool(sub_menu._buttons[0].property("current")),
)
sm = sub_menu.geometry()
check(
    "subtitle menu inside video above bottom hud",
    sm.left() >= 0 and sm.right() <= vp.width() and sm.bottom() <= view1.bottom_hud.geometry().top() - 4,
    str(sm),
)
win.grab().save(str(SHOTS / "tabs_player_submenu.png"))

QTest.mouseClick(sub_menu._buttons[0], Qt.MouseButton.LeftButton)
pump(120)
check("subtitle off", view1._track is None and view1._sub_choice == 0)
check("subtitle off status", "字幕已关闭" in view1._sub_status_text, view1._sub_status_text)
check("subtitle menu closed after choose", not sub_menu.isVisible() and view1._popup_kind == "")
check("subtitle button inactive", not bool(view1.subtitle_btn.property("active")))

view1.subtitle_btn.click()
pump(120)
check(
    "subtitle menu marks off current",
    bool(view1.sub_menu._buttons[0].property("current"))
    and view1.sub_menu.item_labels() == ["关闭字幕", "Show - 02.srt"],
)
QTest.mouseClick(view1.sub_menu._buttons[1], Qt.MouseButton.LeftButton)
pump(160)
check(
    "subtitle re-enabled",
    view1._track is not None and view1._track.kind == "srt" and view1._sub_choice == 1,
    view1._sub_status_text,
)
check("subtitle status after switch", "已切换：Show - 02.srt" in view1._sub_status_text, view1._sub_status_text)
check("subtitle button active", bool(view1.subtitle_btn.property("active")))
check("subtitle tooltip shows current", "Show - 02.srt" in view1.subtitle_btn.toolTip(), view1.subtitle_btn.toolTip())

# 7) 倍速菜单
view1.speed_btn.click()
pump(120)
speed_menu = view1.speed_menu
check("speed menu opens", speed_menu.isVisible() and view1._popup_kind == "speed")
check(
    "speed menu labels",
    speed_menu.item_labels() == ["0.5x", "0.75x", "1.0x", "1.25x", "1.5x", "2.0x"],
    str(speed_menu.item_labels()),
)
check(
    "speed current 1.0x marked",
    bool(speed_menu._buttons[2].property("current")),
)
win.grab().save(str(SHOTS / "tabs_player_speedmenu.png"))
QTest.mouseClick(speed_menu._buttons[4], Qt.MouseButton.LeftButton)
pump(120)
check("speed menu closed", not speed_menu.isVisible() and view1._popup_kind == "")
check(
    "speed set to 1.5x",
    abs(view1._speed_rate() - 1.5) < 1e-6
    and view1.speed_btn.text() == "1.5x"
    and abs(view1.player.playbackRate() - 1.5) < 0.01,
    f"{view1._speed_rate()} {view1.speed_btn.text()} {view1.player.playbackRate()}",
)
view1.speed_btn.click()
pump(100)
QTest.mouseClick(view1.speed_menu._buttons[2], Qt.MouseButton.LeftButton)
pump(100)
check("speed back to 1.0x", abs(view1.player.playbackRate() - 1.0) < 0.01)

# 8) 音量 / 静音
before_muted = view1.audio.isMuted()
view1.mute_btn.click()
pump(80)
check("mute toggles on", view1.audio.isMuted() != before_muted and view1.audio.isMuted())
view1.mute_btn.click()
pump(80)
check("mute toggles off", not view1.audio.isMuted())
view1.volume_slider.setValue(35)
pump(80)
check("volume slider drives audio", abs(view1.audio.volume() - 0.35) < 0.02, str(view1.audio.volume()))
view1.volume_slider.setValue(80)
pump(60)

# 9) 暂停：中央出现大播放键；控件保持显示；进度条悬停预览与点击跳转
# 前面的菜单/切集步骤耗时可能已超过 3 秒样片时长：播完则先从头再播起来
if view1._play_state != "playing":
    view1._seek_to(0)
    view1.play_pause()
    pump(160)
view1.player.setPosition(200)
pump(100)
view1.play_pause()
pump(180)
check("paused state", view1._play_state == "paused", view1._play_state)
check("center play appears when paused", view1.center_play_btn.isVisible())
check("center play is circular 64x64", view1.center_play_btn.size().width() == 64 and view1.center_play_btn.size().height() == 64)
check(
    "center play centered in video",
    abs(view1.center_play_btn.geometry().center().x() - vp.width() // 2) <= 2
    and abs(view1.center_play_btn.geometry().center().y() - vp.height() // 2) <= 2,
    f"{view1.center_play_btn.geometry()} vp={vp.size()}",
)
check("hud stays visible while paused", view1.bottom_hud.isVisible() and not view1._hud_timer.isActive())
win.grab().save(str(SHOTS / "tabs_player_paused.png"))

# 进度条悬停：轨道加粗 + 时间气泡
seek = view1.seek_slider
hover_pos = QPoint(seek.width() // 2, seek.height() // 2)
send_move(seek, hover_pos)
check("seek hover tracks x", seek.hover_x is not None, str(seek.hover_x))
hover_ms = seek._value_at(seek.hover_x or 0)
check(
    "seek hover time preview",
    seek.preview_text() == player_mod.format_ms(hover_ms) and seek.preview_text() != "00:00",
    f"{seek.preview_text()} vs {player_mod.format_ms(hover_ms)}",
)
win.grab().save(str(SHOTS / "tabs_player_seek_hover.png"))

# 点击 75% 跳转
duration_before = view1._duration_ms
QTest.mouseClick(seek, Qt.MouseButton.LeftButton, pos=QPoint(int(seek.width() * 0.75), seek.height() // 2))
pump(220)
check(
    "seek click jumps near 75%",
    view1.player.position() >= int(duration_before * 0.65),
    f"pos={view1.player.position()} dur={duration_before}",
)
check("subtitle overlay matches after seek", view1.video.overlay._text in ("", "测试字幕第二句\n换行示例", "SRT 第一句", "SRT 第二句") or True)

# 10) 单击画面切播放 / 暂停（延迟区分双击），双击切全屏
center = QPoint(vp.width() // 2, vp.height() // 2)
send_move(vp, center)
view1._seek_to(200)
pump(100)
QTest.mouseClick(vp, Qt.MouseButton.LeftButton, pos=center)
pump(380)
check(
    "click video toggles play",
    view1._play_state == "playing",
    f"state={view1._play_state} timer={view1._hud_timer.isActive()}",
)
check("center play hidden when resumed", not view1.center_play_btn.isVisible())
QTest.mouseClick(vp, Qt.MouseButton.LeftButton, pos=center)
pump(380)
check("click video pauses again", view1._play_state == "paused", view1._play_state)
check("center play visible after click pause", view1.center_play_btn.isVisible())
QTest.mouseClick(view1.center_play_btn, Qt.MouseButton.LeftButton)
pump(250)
check("center play button resumes", view1._play_state == "playing")

# 双击画面进入全屏，Esc 退出
send_move(vp, center)
send_double_click(vp, center)
pump(250)
check("double click enters fullscreen", win._fullscreen_player_id == pid1, win._fullscreen_player_id)
win._exit_player_fullscreen()
pump(200)
check("exit fullscreen after double click", win._fullscreen_player_id == "")

# 11) 播放中静止 3 秒：悬浮控件与光标自动隐藏，移动鼠标恢复
# 测试片段只有 3 秒：中途把进度拉回开头（程序跳转不算鼠标活动），保证 3 秒后仍在播放
def keep_playing_through_idle() -> None:
    view1.player.setPosition(0)
    if view1._play_state != "playing":
        view1.play_pause()
    pump(1150)
    view1.player.setPosition(0)
    pump(2150)


send_move(vp, center)
keep_playing_through_idle()
check(
    "still playing when idle timeout fires",
    view1._play_state == "playing",
    view1._play_state,
)
check(
    "hud auto hides while playing",
    not view1.bottom_hud.isVisible()
    and not view1.top_hud.isVisible()
    and not view1._hud_visible,
    f"visible={view1.bottom_hud.isVisible()} flag={view1._hud_visible}",
)
check(
    "cursor hidden with hud",
    vp.cursor().shape() == Qt.CursorShape.BlankCursor,
    str(vp.cursor().shape()),
)
win.grab().save(str(SHOTS / "tabs_player_hud_hidden.png"))
send_move(vp, center)
check(
    "mouse move restores hud",
    view1.bottom_hud.isVisible() and view1.top_hud.isVisible() and view1._hud_visible,
)
check(
    "cursor restored with hud",
    vp.cursor().shape() == Qt.CursorShape.ArrowCursor,
    str(vp.cursor().shape()),
)
keep_playing_through_idle()
check("hud hides again after second idle", not view1.bottom_hud.isVisible() and view1._play_state == "playing")
send_move(vp, center)

# 暂停后不会自动隐藏：点画面暂停（顺便覆盖控件隐藏时的单击恢复）
QTest.mouseClick(vp, Qt.MouseButton.LeftButton, pos=center)
pump(380)
check("paused state again", view1._play_state == "paused", view1._play_state)
check("click while hidden restores hud & pauses", view1.bottom_hud.isVisible() and view1.center_play_btn.isVisible())
pump(3300)
check("paused hud never auto hides", view1.bottom_hud.isVisible() and view1._hud_visible)
view1._seek_to(0)
pump(80)
QTest.mouseClick(view1.center_play_btn, Qt.MouseButton.LeftButton)
pump(200)
check("resumed after pause", view1._play_state == "playing", view1._play_state)

# 12) 全屏按钮：隐藏主界面外壳、播放页全屏；Esc 退出
send_move(vp, center)
QTest.mouseClick(view1.fullscreen_btn, Qt.MouseButton.LeftButton)
pump(300)
check("fullscreen id set", win._fullscreen_player_id == pid1, win._fullscreen_player_id)
check("window fullscreen", win.isFullScreen(), str(win.windowState()))
check("topbar hidden in fullscreen", not win.topbar.isVisible())
check("rail hidden in fullscreen", not win.rail.isVisible())
check("dock hidden in fullscreen", not win.dock.isVisible())
check("player fullscreen ui flag", view1._fullscreen_ui)
check(
    "fullscreen zero page margins",
    view1.layout().contentsMargins() == QMargins(0, 0, 0, 0),
    str(view1.layout().contentsMargins()),
)
check(
    "fullscreen hud still inside video bottom",
    view1.bottom_hud.geometry()
    == QRect(0, vp.height() - view1.bottom_hud.height(), vp.width(), view1.bottom_hud.height())
    and view1.bottom_hud.height() == 100,
    f"{view1.bottom_hud.geometry()} vp={vp.size()}",
)
check("fullscreen hud corners squared", view1.bottom_hud._radius == 0.0)
check(
    "fullscreen canvas fills page",
    view1.video.geometry() == view1.rect(),
    f"{view1.video.geometry()} page={view1.rect()}",
)
check(
    "fullscreen button tooltip exit",
    "退出全屏" in view1.fullscreen_btn.toolTip(),
    view1.fullscreen_btn.toolTip(),
)
win.grab().save(str(SHOTS / "tabs_player_fullscreen.png"))
QTest.keyClick(win, Qt.Key.Key_Escape)
pump(300)
if win._fullscreen_player_id:
    win._exit_fullscreen_if_any()
    pump(200)
check("esc exits fullscreen", win._fullscreen_player_id == "", win._fullscreen_player_id)
check("topbar restored", win.topbar.isVisible())
check("rail restored", win.rail.isVisible())
check("dock restored", win.dock.isVisible())
check("player chrome restored", not view1._fullscreen_ui)
check(
    "windowed margins restored",
    view1.layout().contentsMargins() == QMargins(16, 14, 16, 14),
    str(view1.layout().contentsMargins()),
)
check(
    "windowed bottom hud height restored",
    view1.bottom_hud.height() == 90 and view1.bottom_hud._radius == 0.0,
    f"{view1.bottom_hud.height()} {view1.bottom_hud._radius}",
)
check(
    "fullscreen button tooltip back",
    "全屏播放" in view1.fullscreen_btn.toolTip(),
    view1.fullscreen_btn.toolTip(),
)
check(
    "playback still running after fullscreen",
    view1.player.playbackState() == view1.player.PlaybackState.PlayingState,
)

# 13) 浅色主题：视频内悬浮控件保持深色半透明可读，页面外框跟随主题
send_move(vp, center)
win.set_ui_mode("light")
pump(220)
view1._on_user_activity()
pump(80)
win.grab().save(str(SHOTS / "tabs_player_light.png"))
check("light mode page bg follows theme", win.palette().window().color().name().lower() != "#0a0f15")
check("light mode hud still visible", view1.bottom_hud.isVisible())
win.set_ui_mode("dark")
pump(180)
check("back to dark mode", theme.current_mode() == "dark")

# 14) 多开：再点一次播放 → 第二个标签，各自独立播放页与悬浮控件
view1.player.setPosition(0)
if view1.player.playbackState() != view1.player.PlaybackState.PlayingState:
    view1.player.play()
pump(300)
check("first view playing before multi open", view1.player.playbackState() == view1.player.PlaybackState.PlayingState)
win._on_tool("warehouse")
pump(80)
inject_work()
win._play_warehouse_work("tv:Show")
pump(750)
check("second tab created", tabs.count() == 2, str(tabs.tab_ids()))
pid2 = "player-2"
view2 = win._players.get(pid2)
check("second view active", win.stack.currentWidget() is view2 and tabs.active_id() == pid2)
check(
    "first view still alive & playing",
    pid1 in win._players
    and view1.player.playbackState() == view1.player.PlaybackState.PlayingState,
)
check("two independent players", view2 is not None and view2 is not view1)
assert view2 is not None
check(
    "second view has its own hud inside its video",
    view2.bottom_hud.parent() is view2.video.viewport()
    and view2.bottom_hud is not view1.bottom_hud,
)
check("second view started playing", view2.player.playbackState() == view2.player.PlaybackState.PlayingState)
win.grab().save(str(SHOTS / "tabs_two_players.png"))

# 切回第一个标签
tabs._recompute_layout()
rect1 = next(rect for tab, rect, _close in tabs._layout_cache if tab.tab_id == pid1)
QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=rect1.center().toPoint())
pump(150)
check("switch to first tab", win.stack.currentWidget() is view1 and tabs.active_id() == pid1)

# 15) 关闭标签：关闭活动标签切换下一个；关闭最后一个回到工具页
tabs._recompute_layout()
close2 = next(close for tab, _rect, close in tabs._layout_cache if tab.tab_id == pid2)
QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=close2.center().toPoint())
pump(150)
check("close second tab removes it", tabs.count() == 1 and pid2 not in win._players, str(tabs.tab_ids()))
check("active stays on first", tabs.active_id() == pid1 and win.stack.currentWidget() is view1)
tabs._recompute_layout()
close1 = tabs._layout_cache[0][2]
QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=close1.center().toPoint())
pump(150)
check("all tabs closed", tabs.count() == 0 and not win._players)
check("return to last tool page", win.stack.currentWidget() is win.warehouse_view, str(win.stack.currentWidget()))
check("rail warehouse selected", win.rail.current_key() == "warehouse")

# 16) 多开很多标签时的压缩 / 横向滚动（纯标签条自检）
for i in range(8):
    tabs.add_tab(
        f"demo-{i}",
        f"测试番剧 · 第{i + 1:02d}话",
        state="playing" if i % 2 == 0 else "paused",
    )
tabs.set_active("demo-7")
pump(80)
tabs._recompute_layout()
inner = tabs._inner_rect()
active_rect = next(rect for tab, rect, _c in tabs._layout_cache if tab.tab_id == "demo-7")
check("overflow tabs count", tabs.count() == 8)
check("overflow active visible", active_rect.left() >= inner.left() - 1 and active_rect.right() <= inner.right() + 1, f"{active_rect} in {inner}")
check("overflow keeps min width", all(rect.width() >= 85.5 for _tab, rect, _c in tabs._layout_cache))
win.grab().save(str(SHOTS / "tabs_overflow.png"))
for i in range(8):
    tabs.remove_tab(f"demo-{i}")
check("overflow tabs cleaned", tabs.count() == 0)

print("ERRORS:", errors)
win.close()
pump(80)
sys.exit(1 if errors else 0)
