"""内置播放器键盘快捷键测试：真实焦点 / 事件分发下 ←/→ 快退快进与 ↑/↓ 音量。"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import PlayerView  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class PlayerShortcutTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self.view = PlayerView(ConsoleWidget(), config_mod.Config())
        self.addCleanup(self.view.shutdown)
        self.view.resize(960, 640)
        self.view._duration_ms = 120_000
        self.view.seek_slider.setRange(0, 120_000)
        self.pos = 60_000
        self.view.seek_slider.setValue(self.pos)
        self.view._video_path = Path("episode.mkv")

        def record_position(target: int) -> None:
            self.pos = max(0, min(120_000, int(target)))

        pos_patch = patch.object(
            self.view.player, "position", side_effect=lambda: self.pos
        )
        pos_patch.start()
        self.addCleanup(pos_patch.stop)
        set_patch = patch.object(
            self.view.player, "setPosition", side_effect=record_position
        )
        set_patch.start()
        self.addCleanup(set_patch.stop)

    def _show(self) -> None:
        self.view.show()
        _app().processEvents()
        _app().processEvents()

    def test_arrow_keys_work_right_after_player_is_shown(self) -> None:
        self._show()
        focus = _app().focusWidget()
        self.assertIs(focus, self.view, "播放页显示后焦点不应落在视频画布上")
        self.assertIsNot(self.view.video.focusPolicy(), Qt.FocusPolicy.StrongFocus)

        QTest.keyClick(focus, Qt.Key.Key_Left)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 50_000, "← 应快退 10 秒")

        QTest.keyClick(focus, Qt.Key.Key_Right)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 60_000, "→ 应快进 10 秒")

        self.view.volume_slider.setValue(80)
        QTest.keyClick(focus, Qt.Key.Key_Up)
        _app().processEvents()
        self.assertEqual(self.view.volume_slider.value(), 85, "↑ 应提高音量 5")

        QTest.keyClick(focus, Qt.Key.Key_Down)
        _app().processEvents()
        self.assertEqual(self.view.volume_slider.value(), 80, "↓ 应降低音量 5")

    def test_clicking_video_keeps_arrow_shortcuts_on_player(self) -> None:
        self._show()
        QTest.mouseClick(
            self.view.video.viewport(),
            Qt.MouseButton.LeftButton,
            pos=QPoint(180, 140),
        )
        _app().processEvents()
        self.assertIs(_app().focusWidget(), self.view, "点击画面不应把焦点吸到视频画布")

        QTest.keyClick(_app().focusWidget(), Qt.Key.Key_Left)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 50_000)

        QTest.keyClick(_app().focusWidget(), Qt.Key.Key_Up)
        _app().processEvents()
        self.assertEqual(self.view.volume_slider.value(), 85)

    def test_video_canvas_does_not_swallow_arrow_keys_when_focused(self) -> None:
        self._show()
        self.view.video.setFocus()
        _app().processEvents()
        # 平台 / 辅助功能强行把焦点给画布时，画布也应把方向键交还给播放页
        QTest.keyClick(self.view.video, Qt.Key.Key_Left)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 50_000)

        QTest.keyClick(self.view.video, Qt.Key.Key_Up)
        _app().processEvents()
        self.assertEqual(self.view.volume_slider.value(), 85)

        QTest.keyClick(self.view.video, Qt.Key.Key_Right)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 60_000)

    def test_custom_seek_seconds_from_config_applies_immediately(self) -> None:
        self.view.cfg.player_seek_seconds = 15
        self.view.apply_config()
        self.assertEqual(self.view.seek_slider.seek_step_ms, 15_000)
        self._show()
        focus = _app().focusWidget()
        QTest.keyClick(focus, Qt.Key.Key_Left)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 45_000, "← 应快退 15 秒")

        QTest.keyClick(focus, Qt.Key.Key_Right)
        _app().processEvents()
        self.assertEqual(self.view.seek_slider.value(), 60_000, "→ 应快进 15 秒")

    def test_seek_seconds_are_clamped_and_default_to_10(self) -> None:
        self.assertEqual(config_mod.Config().player_seek_seconds, 10)
        self.view.cfg.player_seek_seconds = 0
        self.view.apply_config()
        self.assertEqual(self.view.seek_slider.seek_step_ms, 1_000)
        self.view.cfg.player_seek_seconds = 9999
        self.view.apply_config()
        self.assertEqual(self.view.seek_slider.seek_step_ms, 600_000)


if __name__ == "__main__":
    unittest.main()
