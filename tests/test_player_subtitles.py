"""内置播放器 ASS 滚动 / 动画字幕的界面渲染与播放时钟测试。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import player  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import PlayerView, SubtitleOverlay  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _alpha_bbox(image, *, y_min: int = 0, y_max: int | None = None):
    """返回非透明像素的包围盒 (left, top, right, bottom)；没有内容则 None。"""
    width, height = image.width(), image.height()
    low = max(0, y_min)
    high = min(height, height if y_max is None else y_max)
    left = width
    top = height
    right = -1
    bottom = -1
    for y in range(low, high):
        for x in range(width):
            if image.pixelColor(x, y).alpha() > 10:
                if x < left:
                    left = x
                if x > right:
                    right = x
                if y < top:
                    top = y
                if y > bottom:
                    bottom = y
    if right < 0:
        return None
    return left, top, right, bottom


class SubtitleAnimationGuiTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_banner_renders_at_top_and_scrolls_left(self) -> None:
        path = self._write(
            "banner.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: STAFF,黑体,30,&H00FFFFFF,&HF0000000,&H00040404,&H00000000,-1,0,0,0,100,100,0,0,1,1,0,8,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:20.00,STAFF,,0,0,0,Banner;15;0;50,滚动字幕测试
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(11000))  # 开始后 10 秒
        first = overlay.grab().toImage()
        box1 = _alpha_bbox(first)
        self.assertIsNotNone(box1)
        assert box1 is not None
        self.assertLess(box1[3], 100, "Banner 应该画在画面顶部")
        self.assertIsNone(_alpha_bbox(first, y_min=120), "底部不应再出现滚动字幕")

        overlay.set_frame(track.frame_at(12000))
        box2 = _alpha_bbox(overlay.grab().toImage())
        self.assertIsNotNone(box2)
        assert box2 is not None
        self.assertLess(box2[0], box1[0], "Banner 应从右向左滚动")
        self.assertLess(box2[3], 100)

    def test_positioned_animated_char_draws_at_ass_coordinates(self) -> None:
        path = self._write(
            "motion.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: OPCN,方正大标宋_GBK,41,&H00FFFFFF,&H000000FF,&H00000000,&H00454545,0,0,0,0,100,100,0,0,1,0,4,3,20,20,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:01.00,0:00:02.00,OPCN,,0,0,0,,{\move(100,600,200,600)\fscx120\t(,\fscx100)\alpha&HC8&\fad(200,0)}在
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)

        overlay.set_frame(track.frame_at(1000))
        self.assertIsNone(_alpha_bbox(overlay.grab().toImage()), "淡入起点应完全透明")

        overlay.set_frame(track.frame_at(1500))
        frame = track.frame_at(1500)
        self.assertAlmostEqual(frame.layers[0].x, 150.0, places=2)
        box = _alpha_bbox(overlay.grab().toImage())
        self.assertIsNotNone(box)
        assert box is not None
        # x=150/1280*640=75 且右下对齐；y=600/720*360=300 底边对齐
        self.assertLess(box[0], 80)
        self.assertGreater(box[2], 50)
        self.assertLessEqual(box[2], 82)
        self.assertGreater(box[1], 250)
        self.assertLessEqual(box[3], 304)

    def test_animated_layers_reuse_rendered_sprites(self) -> None:
        """滚动 / 动画每帧只平移位图，不重复描边栅格化文字，也不重建底部字幕。"""
        path = self._write(
            "reuse.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: STAFF,黑体,30,&H00FFFFFF,&HF0000000,&H00040404,&H00000000,-1,0,0,0,100,100,0,0,1,1,0,8,45,45,15,134
Style: OPCN,方正大标宋_GBK,41,&H00FFFFFF,&H000000FF,&H00000000,&H00454545,0,0,0,0,100,100,0,0,1,0,4,3,20,20,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:20.00,STAFF,,0,0,0,Banner;15;0;50,滚动字幕测试
Dialogue: 0,0:00:01.00,0:00:10.00,OPCN,,0,0,0,,{\move(100,600,300,600)}在
Dialogue: 0,0:00:00.00,0:00:30.00,Default,,0,0,0,,底部字幕
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        for ms in (2000, 3000, 4000, 5000):
            overlay.set_frame(track.frame_at(ms))
            self.assertIsNotNone(_alpha_bbox(overlay.grab().toImage()))
        # 滚动 Banner 与移动单字各一张贴图，底部字幕独立一张；时间推进不新增缓存条目
        self.assertEqual(len(overlay._sprite_cache), 2)
        self.assertEqual(len(overlay._plain_cache), 1)

    def test_player_view_animates_subtitles_and_stops_when_paused(self) -> None:
        ass = self._write(
            "move.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: OPCN,黑体,41,&H00FFFFFF,&H000000FF,&H00000000,&H00454545,0,0,0,0,100,100,0,0,1,0,4,3,20,20,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:01.00,0:00:03.00,OPCN,,0,0,0,,{\move(100,600,300,600)}在
""",
        )
        view = PlayerView(ConsoleWidget(), config_mod.Config())
        self.addCleanup(view.shutdown)
        for name in ("stop", "setSource", "play", "setPlaybackRate", "position"):
            patch.object(view.player, name, lambda *args, **kwargs: 0).start()
        self.addCleanup(patch.stopall)

        view._apply_subtitle(ass)
        view._set_play_state("playing")
        view._update_subtitle(1000)
        self.assertTrue(view._sub_frame_animated)
        self.assertTrue(view._sub_anim_timer.isActive())
        layer = view.video.overlay._frame.layers[0]
        self.assertAlmostEqual(layer.x, 100.0, places=2)

        # 模拟已经播放 0.5 秒：帧间插值应推进到 1500ms 对应位置 x=150
        view._sub_clock_ms = 1000
        view._sub_clock_time = time.monotonic() - 0.5
        view._on_sub_anim_tick()
        layer = view.video.overlay._frame.layers[0]
        self.assertAlmostEqual(layer.x, 150.0, delta=8.0)

        view._set_play_state("paused")
        view._sync_sub_anim_timer()
        self.assertFalse(view._sub_anim_timer.isActive())

        # 跳到动画已结束的位置后应停表
        view._set_play_state("playing")
        view._update_subtitle(4000)
        self.assertFalse(view._sub_frame_animated)
        self.assertFalse(view._sub_anim_timer.isActive())


if __name__ == "__main__":
    unittest.main()
