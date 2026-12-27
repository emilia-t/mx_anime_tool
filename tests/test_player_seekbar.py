"""内置播放器进度条悬停时间气泡的绘制测试：深底浅字，避免与背景融在一起。"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.gui.player_view import PlayerSeekBar  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class SeekBarPreviewTest(unittest.TestCase):
    def test_preview_bubble_has_dark_background_and_light_text(self) -> None:
        _app()
        bar = PlayerSeekBar()
        bar.resize(500, 30)
        bar.setRange(0, 100_000)
        bar.setValue(20_000)
        bar._hover_x = 200.0
        image = bar.grab().toImage()
        area = [
            QColor(image.pixel(xx, yy))
            for xx in range(160, 241)
            for yy in range(0, 16)
        ]
        dark = [
            c
            for c in area
            if c.red() < 80 and c.green() < 80 and c.blue() < 80
        ]
        bright = [
            c
            for c in area
            if c.red() > 210 and c.green() > 210 and c.blue() > 210
        ]
        # 气泡主体必须是深色底（不再被轨道强调色 / 浅色底覆盖）
        self.assertGreater(len(dark), 150, [c.name() for c in area[:20]])
        # 时间文字必须足够亮，与深色底形成明显反差
        self.assertGreater(len(bright), 8, [c.name() for c in area[:20]])


if __name__ == "__main__":
    unittest.main()
