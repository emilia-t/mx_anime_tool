"""内置播放器加载界面测试：灰色底板、点状环形动效与各播放阶段的显隐。"""

from __future__ import annotations

import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.gui import player_view as pv  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import LoadingOverlay, PlayerView  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


class _FakeFrame:
    """_on_video_frame 只用到 isValid / startTime / toImage 三个接口。"""

    def __init__(self, pts_us: int = 0) -> None:
        self._pts_us = int(pts_us)

    def isValid(self) -> bool:
        return True

    def startTime(self) -> int:
        return self._pts_us

    def toImage(self) -> QImage:
        image = QImage(32, 18, QImage.Format.Format_RGBA8888)
        image.fill(QColor("#204060"))
        return image


class LoadingOverlayTest(unittest.TestCase):
    def test_gray_background_and_dotted_ring_center(self) -> None:
        _app()
        overlay = LoadingOverlay()
        overlay.resize(320, 180)
        overlay.start()
        try:
            self.assertTrue(overlay.is_loading())
            self.assertTrue(overlay._timer.isActive())
            image = overlay.grab().toImage()
            bg = QColor(pv.LOADING_BG)
            # 整块画面是灰色底板（四角与中心都是灰）
            self.assertEqual(QColor(image.pixel(0, 0)), bg)
            self.assertEqual(QColor(image.pixel(319, 179)), bg)
            self.assertEqual(QColor(image.pixel(160, 90)), bg)
            # 中央一圈点：环上存在明显亮于底板的点，且不只一个
            scale = max(0.72, min(1.35, min(320, 180) / 240.0))
            ring_r = pv.LOADING_RING_RADIUS * scale
            bright = 0
            for index in range(pv.LOADING_DOT_COUNT):
                angle = -math.pi / 2 + index * 2 * math.pi / pv.LOADING_DOT_COUNT
                x = int(round(160 + math.cos(angle) * ring_r))
                y = int(round(90 + math.sin(angle) * ring_r))
                if QColor(image.pixel(x, y)).lightness() > bg.lightness() + 25:
                    bright += 1
            self.assertGreaterEqual(bright, 3)
            # 环形动效：推进相位后点阵亮度分布变化（画面不同）
            before = overlay.phase
            overlay.advance(200)
            self.assertNotEqual(overlay.phase, before)
            changed = overlay.grab().toImage()
            self.assertNotEqual(changed, image)
        finally:
            overlay.stop()
        self.assertFalse(overlay.is_loading())
        self.assertFalse(overlay._timer.isActive())
        self.assertTrue(overlay.isHidden())

    def test_dot_opacity_trails_behind_head(self) -> None:
        head = LoadingOverlay.dot_opacity(0, 12, 0.0)
        near = LoadingOverlay.dot_opacity(11, 12, 0.0)
        far = LoadingOverlay.dot_opacity(1, 12, 0.0)
        self.assertAlmostEqual(head, 1.0, places=3)
        self.assertLess(near, head)
        self.assertLess(far, near)
        self.assertGreaterEqual(far, 0.10)


class PlayerLoadingStateTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.video_file = self.root / "ep01.mkv"
        self.video_file.write_bytes(b"")
        self.view = PlayerView(ConsoleWidget(), config_mod.Config())
        if self.view.player is None:
            self.addCleanup(self.view.shutdown)
            self.skipTest("当前环境缺少 QtMultimedia")
        for name in ("stop", "setSource", "play", "setPlaybackRate", "position"):
            patch.object(
                self.view.player, name, lambda *args, **kwargs: 0
            ).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.view.shutdown)

    def test_load_shows_gray_loading_until_buffered(self) -> None:
        self.view.resize(900, 560)
        self.view.show()
        QApplication.processEvents()
        self.assertTrue(self.view._load_video(self.video_file))
        self.assertTrue(self.view.is_loading())
        self.assertTrue(self.view.video.is_loading())
        overlay = self.view.video.loading_overlay
        self.assertEqual(overlay.objectName(), "playerLoadingOverlay")
        self.assertFalse(overlay.isHidden())
        self.assertEqual(overlay.geometry(), self.view.video.viewport().rect())
        self.assertIn("正在加载", self.view.info_label.text())
        self.assertEqual(self.view._play_state, "loading")

        self.view._on_state_changed(QMediaPlayer.PlaybackState.PlayingState)
        # 播放状态先到但媒体还在加载：继续显示加载界面
        self.assertTrue(self.view.is_loading())

        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferedMedia)
        self.assertFalse(self.view.is_loading())
        self.assertFalse(self.view.video.is_loading())
        self.assertTrue(overlay.isHidden())
        self.assertNotIn("正在加载", self.view.info_label.text())

    def test_mid_playback_buffering_shows_loading_again(self) -> None:
        self.view._load_video(self.video_file)
        self.view._on_state_changed(QMediaPlayer.PlaybackState.PlayingState)
        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferedMedia)
        self.assertFalse(self.view.is_loading())

        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferingMedia)
        self.assertTrue(self.view.is_loading())
        self.assertTrue(self.view.video.is_loading())
        self.assertIn("正在加载", self.view.info_label.text())

        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferedMedia)
        self.assertFalse(self.view.is_loading())

    def test_error_stop_and_shutdown_hide_loading(self) -> None:
        self.view._load_video(self.video_file)
        self.view._on_error(QMediaPlayer.Error.FormatError, "坏文件")
        self.assertFalse(self.view.is_loading())
        self.assertFalse(self.view.video.is_loading())

        self.view._load_video(self.video_file)
        self.assertTrue(self.view.is_loading())
        self.view.stop()
        self.assertFalse(self.view.is_loading())

        self.view._load_video(self.video_file)
        self.assertTrue(self.view.is_loading())
        self.view.shutdown()
        self.assertFalse(self.view.is_loading())
        self.assertFalse(self.view.video.is_loading())

    def test_superres_keeps_loading_until_first_frame(self) -> None:
        self.view.set_super_resolution("efficiency")
        self.assertTrue(self.view._sr_active, "离屏环境也应提供 CPU 回退输出层")
        self.view._load_video(self.video_file)
        self.view._on_state_changed(QMediaPlayer.PlaybackState.PlayingState)
        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferedMedia)
        # 超分输出不走 QGraphicsVideoItem：缓冲完成不等于画面已到
        self.assertTrue(self.view.is_loading())

        self.view._on_video_frame(_FakeFrame(1_000_000))
        self.assertFalse(self.view.is_loading())
        self.assertFalse(self.view.video.is_loading())
        self.assertEqual(self.view._video_size, (32, 18))

    def test_frame_gen_keeps_loading_until_first_frame(self) -> None:
        self.view.set_frame_gen("blend")
        self.assertTrue(self.view._fg_active)
        self.view._load_video(self.video_file)
        self.view._on_media_status_changed(QMediaPlayer.MediaStatus.BufferedMedia)
        self.assertTrue(self.view.is_loading())
        self.view._on_video_frame(_FakeFrame())
        self.assertFalse(self.view.is_loading())

    def test_invalid_frame_does_not_dismiss_loading(self) -> None:
        self.view.set_super_resolution("quality")
        self.view._load_video(self.video_file)

        class _BrokenFrame:
            def isValid(self) -> bool:
                return False

        self.view._on_video_frame(_BrokenFrame())
        self.assertTrue(self.view.is_loading())

    def test_normal_output_first_frame_size_can_dismiss_loading(self) -> None:
        self.view._load_video(self.video_file)
        self.view._on_video_size_changed(1920, 1080)
        self.assertFalse(self.view.is_loading())


if __name__ == "__main__":
    unittest.main()
