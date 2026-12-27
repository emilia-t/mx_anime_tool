"""字幕布局测试：旧式 \\a 对齐标签与样式 Alignment 非底部居中的静态字幕定位。"""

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

_STYLE_HEADER = (
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
    "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
)
_EVENT_HEADER = "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _ass(styles: str, events: str) -> str:
    return (
        "[Script Info]\nPlayResX: 1280\nPlayResY: 720\n\n"
        "[V4+ Styles]\n" + _STYLE_HEADER + styles + "\n"
        "[Events]\n" + _EVENT_HEADER + events
    )


class SubtitleLayoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_legacy_a_alignment_tags_position_signs_at_corners(self) -> None:
        styles = (
            "Style: Default,黑体,39,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,1.5,0,2,45,45,15,134\n"
        )
        events = (
            "Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{\\a5\\fad(0,1200)}上左\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{\\a1\\fad(0,1200)}下左\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{\\a3\\fad(0,1200)}下右\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,{\\a7\\fad(0,1200)}上右\n"
        )
        track = player.load_track(self._write("legacy.ass", _ass(styles, events)))
        self.assertTrue(track.ok, track.error)
        expected = {
            "上左": (7, 45.0, 15.0),
            "下左": (1, 45.0, 705.0),
            "下右": (3, 1235.0, 705.0),
            "上右": (9, 1235.0, 15.0),
        }
        frame = track.frame_at(1000)
        self.assertEqual(frame.plain_text, "")
        self.assertEqual(len(frame.layers), 4)
        got = {
            layer.text: (layer.align, round(layer.x, 1), round(layer.y, 1))
            for layer in frame.layers
        }
        self.assertEqual(got, expected)

    def test_style_alignment_moves_static_lyrics_to_top_right(self) -> None:
        styles = (
            "Style: Default,黑体,39,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,1.5,0,2,45,45,15,134\n"
            "Style: Lyric,微软雅黑,33,&H0000FFFF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,3,3,9,15,15,15,1\n"
            "Style: TopNote,黑体,30,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,1,0,8,45,45,15,134\n"
        )
        events = (
            "Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,底部对白\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,Lyric,,0,0,0,,右上角歌词\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,TopNote,,0,0,0,,顶部说明\n"
        )
        track = player.load_track(self._write("align.ass", _ass(styles, events)))
        self.assertTrue(track.ok, track.error)
        frame = track.frame_at(1000)
        self.assertFalse(frame.animated)
        self.assertEqual(frame.plain_text, "底部对白")
        layers = {layer.text: layer for layer in frame.layers}
        lyric = layers["右上角歌词"]
        self.assertEqual((lyric.align, round(lyric.x, 1), round(lyric.y, 1)), (9, 1265.0, 15.0))
        self.assertEqual(lyric.style.primary_color, "#FFFF00")
        note = layers["顶部说明"]
        self.assertEqual((note.align, round(note.x, 1), round(note.y, 1)), (8, 640.0, 15.0))

    def test_stacked_top_right_lyrics_do_not_overlap(self) -> None:
        _app()
        styles = (
            "Style: TopJP,黑体,33,&H000000FF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,1,0,9,15,15,15,1\n"
            "Style: TopCN,黑体,33,&H00FF0000,&H00FF0000,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,1,0,9,15,15,30,1\n"
        )
        events = (
            "Dialogue: 0,0:00:00.00,0:00:05.00,TopJP,,0,0,0,,JP LINE\n"
            "Dialogue: 0,0:00:00.00,0:00:05.00,TopCN,,0,0,0,,CN LINE\n"
        )
        track = player.load_track(self._write("stack.ass", _ass(styles, events)))
        self.assertTrue(track.ok, track.error)
        overlay = SubtitleOverlay()
        overlay.resize(1280, 720)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(1000))
        image = overlay.grab().toImage()

        def bbox(pred):
            points = []
            for y in range(0, 200):
                for x in range(500, 1280):
                    color = image.pixelColor(x, y)
                    if color.alpha() > 180 and pred(color):
                        points.append((x, y))
            if not points:
                return None
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            return min(xs), min(ys), max(xs), max(ys)

        jp = bbox(lambda c: c.red() > 200 and c.green() < 90 and c.blue() < 90)
        cn = bbox(lambda c: c.blue() > 200 and c.red() < 90 and c.green() < 90)
        self.assertIsNotNone(jp, "日文歌词应渲染在右上角")
        self.assertIsNotNone(cn, "中文歌词应渲染在右上角")
        assert jp is not None and cn is not None
        self.assertGreater(jp[0], 500)
        self.assertLess(jp[3], 100)
        self.assertLess(cn[1], 180)
        # 两行歌词应上下错开，不能叠在一起
        self.assertLessEqual(jp[3], cn[1] + 1)

    def test_lyrics_render_in_top_right_region(self) -> None:
        _app()
        styles = (
            "Style: Lyric,黑体,33,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
            "-1,0,0,0,100,100,0,0,1,2,0,9,15,15,15,1\n"
        )
        events = "Dialogue: 0,0:00:00.00,0:00:05.00,Lyric,,0,0,0,,LYRIC\n"
        path = self._write("lyric.ass", _ass(styles, events))
        track = player.load_track(path)
        overlay = SubtitleOverlay()
        overlay.resize(640, 360)
        overlay.set_placeholder(False)
        overlay.set_frame(track.frame_at(1000))
        image = overlay.grab().toImage()
        left, top, right, bottom = 640, 360, -1, -1
        for y in range(0, 360, 2):
            for x in range(0, 640, 2):
                if image.pixelColor(x, y).alpha() > 20:
                    left = min(left, x)
                    top = min(top, y)
                    right = max(right, x)
                    bottom = max(bottom, y)
        self.assertGreaterEqual(right, 0)
        # 右上对齐：文字整体在画面右上区域，而不是掉到底部
        self.assertLess(top, 60)
        self.assertLess(bottom, 160)
        self.assertGreater(left, 300)
        self.assertGreater(right, 600)


if __name__ == "__main__":
    unittest.main()
