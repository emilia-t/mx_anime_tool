"""内置播放器加载阶段的非阻塞与竞态测试（慢盘 / 机械硬盘场景）。"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from minxi.core import config as config_mod  # noqa: E402
from minxi.core import player as player_mod  # noqa: E402
from minxi.gui.console import ConsoleWidget  # noqa: E402
from minxi.gui.player_view import PlayerView  # noqa: E402

_APP: QApplication | None = None


def _app() -> QApplication:
    global _APP
    if _APP is None:
        _APP = QApplication.instance() or QApplication([])
    return _APP


def _pump_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


class PlayerLoadTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.view = PlayerView(ConsoleWidget(), config_mod.Config())
        # 只测字幕加载链路，不让真实媒体后端解码假文件
        for name in ("stop", "setSource", "play", "setPlaybackRate", "position"):
            patch.object(self.view.player, name, lambda *args, **kwargs: 0).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.view.shutdown)

    def _write_sub(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_slow_disk_scan_does_not_block_ui(self) -> None:
        """外挂查找 + 内嵌全文件扫描很慢时，_load_video 必须立即返回。"""
        video = self.root / "ep01.mkv"
        video.write_bytes(b"")
        sub = self._write_sub(
            "ep01.ass",
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,你好\n",
        )
        entered = threading.Event()
        release = threading.Event()
        scan_done = threading.Event()

        def slow_find(path: Path) -> list[Path]:
            entered.set()
            release.wait(5)
            return [sub]

        def slow_embedded(path: Path, *, should_cancel=None) -> list:
            scan_done.set()
            return []

        with (
            patch(
                "minxi.gui.player_view.player_mod.find_subtitles",
                side_effect=slow_find,
            ),
            patch(
                "minxi.gui.player_view.player_mod.read_embedded_subtitles",
                side_effect=slow_embedded,
            ),
        ):
            started = time.monotonic()
            self.assertTrue(self.view._load_video(video))
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5, "加载视频时主线程被慢盘 IO 阻塞")
            self.assertTrue(entered.wait(2))
            self.assertFalse(scan_done.is_set())
            release.set()
            self.assertTrue(
                _pump_until(lambda: scan_done.is_set() and self.view._track is not None)
            )
            self.assertEqual(self.view._sub_paths, [sub])
            self.assertEqual(self.view._track.text_at(1500), "你好")

    def test_switch_video_cancels_stale_scan(self) -> None:
        """切集时旧的内嵌扫描被取消，旧结果不得覆盖新视频的字幕。"""
        a = self.root / "a.mkv"
        b = self.root / "b.mkv"
        a.write_bytes(b"")
        b.write_bytes(b"")
        sub_b = self._write_sub("b.srt", "1\n00:00:01,000 --> 00:00:02,000\nB\n")
        entered = threading.Event()
        release = threading.Event()
        old_cancel = threading.Event()
        new_done = threading.Event()

        def slow_embedded(path: Path, *, should_cancel=None) -> list:
            if path == a:
                entered.set()
                while not release.wait(0.01):
                    if should_cancel is not None and should_cancel():
                        old_cancel.set()
                        return []
            new_done.set()
            return []

        with (
            patch(
                "minxi.gui.player_view.player_mod.find_subtitles",
                side_effect=lambda path: [sub_b] if path == b else [],
            ),
            patch(
                "minxi.gui.player_view.player_mod.read_embedded_subtitles",
                side_effect=slow_embedded,
            ),
        ):
            self.view._load_video(a)
            self.assertTrue(entered.wait(2))
            self.view._load_video(b)
            self.assertTrue(_pump_until(lambda: old_cancel.is_set() and new_done.is_set()))
            release.set()
            self.assertTrue(_pump_until(lambda: self.view._track is not None))
            self.assertEqual(self.view._sub_paths, [sub_b])
            self.assertEqual(self.view._track.text_at(1500), "B")

    def test_manual_select_subtitle_loads_in_background(self) -> None:
        """手动切换外挂字幕（如大 SUP）也不能卡住界面。"""
        video = self.root / "ep01.mkv"
        video.write_bytes(b"")
        sub1 = self._write_sub("ep01.sc.ass", "[Events]\n")
        sub2 = self._write_sub(
            "ep01.srt", "1\n00:00:01,000 --> 00:00:02,000\n切换成功\n"
        )
        self.view._sub_paths = [sub1, sub2]
        self.view._sub_choice = 1
        release = threading.Event()
        entered = threading.Event()
        real_load = player_mod.load_track

        def slow_load(path: Path):
            if path == sub2:
                entered.set()
                release.wait(5)
            return real_load(path)

        with patch(
            "minxi.gui.player_view.player_mod.load_track", side_effect=slow_load
        ):
            started = time.monotonic()
            self.view.select_subtitle(2)
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertTrue(entered.wait(2))
            release.set()
            self.assertTrue(
                _pump_until(
                    lambda: self.view._track is not None
                    and self.view._track.text_at(1500) == "切换成功"
                )
            )

    def test_shutdown_cancels_pending_scan(self) -> None:
        """关闭播放页时取消后台扫描，避免继续读盘。"""
        video = self.root / "ep01.mkv"
        video.write_bytes(b"")
        entered = threading.Event()
        release = threading.Event()
        cancel_state: list[bool] = []

        def slow_embedded(path: Path, *, should_cancel=None) -> list:
            entered.set()
            release.wait(5)
            cancel_state.append(bool(should_cancel and should_cancel()))
            return []

        with (
            patch(
                "minxi.gui.player_view.player_mod.find_subtitles",
                return_value=[],
            ),
            patch(
                "minxi.gui.player_view.player_mod.read_embedded_subtitles",
                side_effect=slow_embedded,
            ),
        ):
            self.view._load_video(video)
            self.assertTrue(entered.wait(2))
            self.view.shutdown()
            release.set()
            self.assertTrue(_pump_until(lambda: bool(cancel_state)))
            self.assertTrue(cancel_state[0])


if __name__ == "__main__":
    unittest.main()
