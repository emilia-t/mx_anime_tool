"""字幕颜色渲染测试：ASS 样式 / 内联颜色标签、SRT/VTT <font> 着色与像素校验。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import player  # noqa: E402
from minxi.gui.player_view import SubtitleOverlay  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _has_color(image, target: str, *, tol: int = 45) -> bool:
    """画面里是否有接近 target 的高饱和填充像素（忽略透明与描边混合）。"""
    r, g, b = (int(target[i : i + 2], 16) for i in (1, 3, 5))
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            color = image.pixelColor(x, y)
            if color.alpha() < 180:
                continue
            if (
                abs(color.red() - r) <= tol
                and abs(color.green() - g) <= tol
                and abs(color.blue() - b) <= tol
            ):
                return True
    return False


class SubtitleColorParseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_ass_inline_colors_and_style_color_parsed_into_runs(self) -> None:
        path = self._write(
            "color.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,黑体,48,&H0000FF00,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134
Style: Yellow,黑体,40,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:10.00,Default,,0,0,0,,前{\c&H0000FF&}红{\1c&HFF0000&}蓝
Dialogue: 0,0:00:00.00,0:00:10.00,Default,,0,0,0,,{\rYellow}整句黄
Dialogue: 0,0:00:00.00,0:00:10.00,Default,,0,0,0,,{\c&H00FFFF&\3c&H0000FF&}描边红
Dialogue: 1,0:00:00.00,0:00:10.00,Default,,0,0,0,,{\pos(100,100)\c&HFF00FF&}粉
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(
            [(run.text, run.color) for run in track.cues[0].runs],
            [("前", ""), ("红", "#FF0000"), ("蓝", "#0000FF")],
        )
        self.assertEqual(
            [(run.text, run.color) for run in track.cues[1].runs],
            [("整句黄", "#FFFF00")],
        )
        self.assertEqual(
            track.cues[2].runs[0].outline_color,
            "#FF0000",
        )
        frame = track.frame_at(1000)
        self.assertEqual(
            [(run.text, run.color, run.outline_color) for run in frame.plain_runs],
            [
                ("前", "#00FF00", "#000000"),
                ("红", "#FF0000", "#000000"),
                ("蓝", "#0000FF", "#000000"),
                ("\n", "", ""),
                ("整句黄", "#FFFF00", "#000000"),
                ("\n", "", ""),
                ("描边红", "#FFFF00", "#FF0000"),
            ],
        )
        self.assertEqual(frame.layers[0].runs[0].color, "#FF00FF")

    def test_ass_transition_color_does_not_override_static_color(self) -> None:
        # \t(...,\c&H...) 是动画，不应把整句静态着色改成目标色
        path = self._write(
            "movecolor.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,黑体,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:03.00,Default,,0,0,0,,{\c&H00FF00&\t(0,1000,\c&H0000FF&)}文字
""",
        )
        track = player.load_track(path)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(track.cues[0].runs[0].color, "#00FF00")

    def test_srt_and_vtt_font_color_tags(self) -> None:
        srt = self._write(
            "color.srt",
            '1\n00:00:00,000 --> 00:00:05,000\n<font color="#FF0000">红</font>'
            "<font color='lime'>绿</font>普通\n",
        )
        track = player.load_track(srt)
        self.assertTrue(track.ok, track.error)
        self.assertEqual(
            [(run.text, run.color) for run in track.cues[0].runs],
            [("红", "#FF0000"), ("绿", "#00FF00"), ("普通", "")],
        )
        frame = track.frame_at(1000)
        self.assertEqual(frame.plain_text, "红绿普通")
        self.assertEqual(frame.plain_runs[0].color, "#FF0000")
        self.assertEqual(frame.plain_runs[1].color, "#00FF00")

        vtt = self._write(
            "color.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:05.000\n"
            '<span style="color: #0000ff">蓝字</span>\n',
        )
        vt = player.load_track(vtt)
        self.assertTrue(vt.ok, vt.error)
        self.assertEqual(
            [(run.text, run.color) for run in vt.cues[0].runs],
            [("蓝字", "#0000FF")],
        )


class SubtitleColorRenderTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_plain_subtitle_renders_multiple_inline_colors(self) -> None:
        path = self._write(
            "plain.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,黑体,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:10.00,Default,,0,0,0,,{\c&H0000FF&}红{\c&H00FF00&}绿{\c&HFF0000&}蓝
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(1000))
        image = overlay.grab().toImage()
        self.assertTrue(_has_color(image, "#FF0000"), "普通字幕应渲染内联红色")
        self.assertTrue(_has_color(image, "#00FF00"), "普通字幕应渲染内联绿色")
        self.assertTrue(_has_color(image, "#0000FF"), "普通字幕应渲染内联蓝色")

    def test_plain_subtitle_uses_ass_style_primary_color(self) -> None:
        path = self._write(
            "style.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sign,黑体,40,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:10.00,Sign,,0,0,0,,黄色招牌
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        self.assertFalse(track.frame_at(1000).animated)
        overlay.set_frame(track.frame_at(1000))
        self.assertTrue(_has_color(overlay.grab().toImage(), "#FFFF00"))

    def test_positioned_layer_renders_inline_colors(self) -> None:
        path = self._write(
            "pos.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: OPCN,黑体,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:00.00,0:00:10.00,OPCN,,0,0,0,,{\pos(640,360)\c&HFF00FF&}粉{\c&H00FFFF&}黄
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(1000))
        image = overlay.grab().toImage()
        self.assertTrue(_has_color(image, "#FF00FF"), "定位图层应渲染粉色段")
        self.assertTrue(_has_color(image, "#FFFF00"), "定位图层应渲染黄色段")

    def test_srt_font_color_rendered(self) -> None:
        path = self._write(
            "font.srt",
            '1\n00:00:00,000 --> 00:00:10,000\n<font color="#FF0000">红字</font>白字\n',
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(1000))
        self.assertTrue(_has_color(overlay.grab().toImage(), "#FF0000"))

    def test_colored_layers_reuse_sprite_cache(self) -> None:
        path = self._write(
            "cache.ass",
            r"""[Script Info]
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: OPCN,黑体,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,45,45,15,134

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:00.00,0:00:10.00,OPCN,,0,0,0,,{\move(100,600,300,600)\c&H0000FF&}红{\c&HFF0000&}蓝
""",
        )
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        for ms in (1000, 2000, 3000):
            overlay.set_frame(track.frame_at(ms))
            self.assertIsNotNone(overlay.grab().toImage())
        self.assertEqual(len(overlay._sprite_cache), 1)


if __name__ == "__main__":
    unittest.main()
