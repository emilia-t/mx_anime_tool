"""离屏自检：动漫仓库详情页新增的「立即播放」「搜索字幕」按钮与刷新流程。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import library  # noqa: E402
from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

OUT = Path(__file__).resolve().parent
DEMO = OUT / "playercheck" / "demo.mp4"


def pump(ms: int = 120) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def make_fixture() -> tuple[Path, Path, Path, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="minxi_detail_actions_"))
    tv = tmp / "tv"
    movie = tmp / "movie"
    tv.mkdir()
    movie.mkdir()
    # 有正片视频的番剧
    show_dir = tv / "测试番"
    show_dir.mkdir()
    show_video = show_dir / "[Group] Demo Anime [01][1080P][BDRip].mp4"
    shutil.copy2(DEMO, show_video)
    (show_dir / "PV").mkdir()
    shutil.copy2(DEMO, show_dir / "PV" / "[Group] Demo Anime [PV01][1080P].mp4")
    # 没有视频的作品（按钮应禁用）
    empty_dir = tv / "空作品"
    empty_dir.mkdir()
    (empty_dir / "readme.txt").write_text("no video", encoding="utf-8")
    # 剧场版视频
    movie_dir = movie / "剧场版测试"
    movie_dir.mkdir()
    movie_video = movie_dir / "[Group] Demo Movie [1080P].mp4"
    shutil.copy2(DEMO, movie_video)

    scan_result = library.scan(str(tv), str(movie))
    idx = library.build(scan_result, mode="local")
    index_path = tmp / "index.json"
    library.save_index(idx, index_path)

    cfg_path = tmp / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "library_tv_root": str(tv),
                "library_movie_root": str(movie),
                "library_index_path": str(index_path),
                "ui_mode": "dark",
                "dock_width": 348,
                "console_height": 360,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    os.environ[config_mod.ENV_CONFIG] = str(cfg_path)
    os.environ["APPDATA"] = str(tmp / "appdata")
    return tmp, index_path, show_video, movie_video


def main() -> None:
    tmp, index_path, show_video, movie_video = make_fixture()
    app = QApplication(sys.argv[:1])
    theme.apply_theme(app, "dark")
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(1440, 900)
    window.show()
    pump(260)

    window._on_tool("warehouse")
    pump(260)
    view = window.warehouse_view
    cards = view.cards
    panel = window.detail_panel
    print("cards:", cards.card_count(), "cols:", cards.column_count())
    assert cards.card_count() == 3

    def card_for(work_id: str):
        return next(c for c in cards._cards if c.work_id == work_id)

    def click_card(work_id: str) -> None:
        card = card_for(work_id)
        QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=card.rect().center())
        pump(360)

    # 1) 番剧详情：两个按钮存在、启用、布局不重叠
    click_card("tv:测试番")
    assert panel.isVisible() and panel._state == "shown"
    print("buttons:", panel.play_btn.text(), panel.play_btn.objectName(),
          "|", panel.sub_btn.text(), panel.sub_btn.objectName())
    assert panel.play_btn.text() == "立即播放"
    assert panel.sub_btn.text() == "搜索字幕"
    assert panel.play_btn.isEnabled() and panel.sub_btn.isEnabled()
    pg, sg = panel.play_btn.geometry(), panel.sub_btn.geometry()
    print("primary geom:", pg.getRect(), "|", sg.getRect(), "body w:", panel.body.width())
    assert pg.width() >= 60 and sg.width() >= 60
    assert pg.y() == sg.y() and not pg.intersects(sg)
    assert sg.right() <= panel.body.width()
    assert not pg.intersects(panel.open_dir_btn.geometry())
    assert "Demo Anime" in panel.play_btn.toolTip()
    assert "AI" in panel.sub_btn.toolTip() and "同作品同集" in panel.sub_btn.toolTip()

    window.grab().save(str(OUT / "detail_actions_dark.png"))
    panel.grab().save(str(OUT / "detail_actions_panel_dark.png"))
    btn_img = panel.play_btn.grab().toImage()
    play_px = btn_img.pixelColor(btn_img.width() // 4, btn_img.height() // 2).name()
    sub_img = panel.sub_btn.grab().toImage()
    sub_px = sub_img.pixelColor(sub_img.width() // 2, 1).name()
    print("primary button px:", play_px, "| accent border px:", sub_px)
    # 「立即播放」主按钮必须是青绿实底（滚动视口透明声明不能把子按钮背景冲掉）
    assert play_px == theme.TEAL.lower(), play_px
    # 「搜索字幕」次按钮边框为青绿（1px 边框在 1.25 缩放下有抗锯齿混色，只校验偏青绿）
    assert int(sub_px[3:5], 16) > int(sub_px[1:3], 16), sub_px

    # 2) 搜索字幕：替换对话框入口，模拟下载补齐 -> 关闭后应重扫作品并写回索引
    import minxi.gui.main_window as mw_mod

    original_open_dialog = mw_mod.open_dialog
    calls: list[tuple[str, list[Path]]] = []

    def fake_open_dialog(parent, keyword, videos, console, cfg, on_changed=None):
        calls.append((keyword, [Path(v) for v in videos]))
        video = Path(videos[0])
        sub = video.with_name(video.stem + ".sc.ass")
        sub.write_text(
            "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:03.00,Default,,0,0,0,,测试字幕\n",
            encoding="utf-8",
        )
        if on_changed is not None:
            on_changed()

    mw_mod.open_dialog = fake_open_dialog
    try:
        panel.sub_btn.click()
        pump(260)
        assert len(calls) == 1, calls
        keyword, videos = calls[0]
        print("subtitle search:", repr(keyword), "videos:", [v.name for v in videos])
        assert keyword == "测试番"
        assert videos == [show_video]  # PV 子目录不混进主分组
        saved_index = json.loads(index_path.read_text(encoding="utf-8"))
        saved_work = next(w for w in saved_index["works"] if w["id"] == "tv:测试番")
        video_res = next(r for r in saved_work["resources"] if r["kind"] == "video")
        print("external subtitles:", video_res["external_subtitles"], "stats sub:",
              saved_work["stats"]["subtitle_video_count"])
        assert len(video_res["external_subtitles"]) == 1
        assert saved_work["stats"]["subtitle_video_count"] == 1
        # 作品里还有一个 PV 视频，所以详情六格的字幕覆盖是 1/2
        print("detail sub tile:", panel.stats._tiles["sub"].value, "state:", panel._state)
        assert panel.stats._tiles["sub"].value == "1/2"
        assert panel._work is not None and panel._work["stats"]["subtitle_video_count"] == 1
        console_text = window.console.output.toPlainText()
        assert "在线搜字幕：测试番（1 个视频）" in console_text
        assert "索引已刷新" in console_text
        panel.grab().save(str(OUT / "detail_actions_after_sub.png"))

        # 3) 立即播放：新建顶栏播放标签并打开这部作品的正片（自动挂载刚才补的字幕）
        panel.play_btn.click()
        pump(600)
        pv = window._players.get(window._active_player_id)
        assert pv is not None, window._players
        print("after play: page is player:", window.stack.currentWidget() is pv,
              "path:", pv._video_path, "tabs:", window.topbar.tabs.count())
        assert window.stack.currentWidget() is pv
        assert pv._video_path == show_video
        assert not panel.isVisible()
        assert window.topbar.tabs.count() == 1
        assert len(pv._sub_paths) == 1 and pv._track is not None, len(pv._sub_paths)
        assert pv.time_label.text() != "00:00 / 00:00"
        print("player info:", pv.info_label.text(), "| time:", pv.time_label.text(),
              "| err:", pv.player.errorString())
        window.grab().save(str(OUT / "detail_actions_player.png"))
    finally:
        mw_mod.open_dialog = original_open_dialog

    # 4) 没有视频的作品：按钮禁用
    window._on_tool("warehouse")
    pump(200)
    click_card("tv:空作品")
    print("empty work buttons:", panel.play_btn.isEnabled(), panel.sub_btn.isEnabled(),
          "| tips:", panel.play_btn.toolTip(), "|", panel.sub_btn.toolTip())
    assert not panel.play_btn.isEnabled() and not panel.sub_btn.isEnabled()
    assert "没有可播放" in panel.play_btn.toolTip()
    assert "没有可补字幕" in panel.sub_btn.toolTip()
    assert "重新构建" in panel.play_btn.toolTip()
    assert "重新构建" in panel.sub_btn.toolTip()
    assert panel.rebuild_hint.isVisible()
    assert "重新构建" in panel.rebuild_hint.text()
    print("rebuild hint:", panel.rebuild_hint.text())

    # 5) 剧场版作品：同样的两个按钮可用，搜字幕走剧场版配对并刷新
    click_card("movie:剧场版测试")
    assert panel.play_btn.isEnabled() and panel.sub_btn.isEnabled()
    calls.clear()
    mw_mod.open_dialog = fake_open_dialog
    try:
        panel.sub_btn.click()
        pump(260)
        assert len(calls) == 1
        keyword, videos = calls[0]
        print("movie subtitle search:", repr(keyword), "videos:", [v.name for v in videos])
        assert keyword == "剧场版测试"
        assert videos == [movie_video]
        saved_index = json.loads(index_path.read_text(encoding="utf-8"))
        saved_work = next(w for w in saved_index["works"] if w["id"] == "movie:剧场版测试")
        video_res = next(r for r in saved_work["resources"] if r["kind"] == "video")
        assert len(video_res["external_subtitles"]) == 1, video_res["external_subtitles"]
        assert saved_work["stats"]["subtitle_video_count"] == 1
        assert panel.stats._tiles["sub"].value == "1/1"
    finally:
        mw_mod.open_dialog = original_open_dialog

    # 6) 窄终端坞 / 白昼主题下按钮仍不重叠、不越界
    window._apply_dock_width(300)
    pump(220)
    pg, sg = panel.play_btn.geometry(), panel.sub_btn.geometry()
    print("narrow 300:", pg.getRect(), sg.getRect(), "body w:", panel.body.width())
    assert pg.width() >= 50 and sg.width() >= 50
    assert pg.y() == sg.y() and not pg.intersects(sg)
    assert sg.right() <= panel.body.width()
    panel.grab().save(str(OUT / "detail_actions_narrow.png"))
    window.set_ui_mode("light")
    pump(180)
    window.grab().save(str(OUT / "detail_actions_light.png"))
    panel.grab().save(str(OUT / "detail_actions_panel_light.png"))
    light_btn = panel.play_btn.grab().toImage()
    light_px = light_btn.pixelColor(light_btn.width() // 4, light_btn.height() // 2).name()
    print("light primary button px:", light_px)
    assert light_px == theme.TEAL.lower(), light_px

    for player in list(window._players.values()):
        player.shutdown()
    window.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print("ALL OK")


if __name__ == "__main__":
    main()
