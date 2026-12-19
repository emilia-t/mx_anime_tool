"""观看历史与视频播放进度存储（minxi.core.watch）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from minxi.core import watch


class TestWatchFormat(unittest.TestCase):
    def test_clock_default_and_format(self) -> None:
        self.assertEqual(watch.format_clock(0), "00:00:00")
        self.assertEqual(watch.format_clock(None), "00:00:00")
        self.assertEqual(watch.format_clock(-5), "00:00:00")
        self.assertEqual(watch.format_clock(999), "00:00:00")
        self.assertEqual(watch.format_clock(1000), "00:00:01")
        self.assertEqual(watch.format_clock(65_000), "00:01:05")
        self.assertEqual(watch.format_clock(3_725_000), "01:02:05")


class TestWatchStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "watch.json"
        self.store = watch.WatchStore(self.path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_defaults_are_zero_and_unplayed(self) -> None:
        self.assertEqual(self.store.video_position("D:/anime/a.mkv"), 0)
        self.assertEqual(self.store.video_duration("D:/anime/a.mkv"), 0)
        self.assertIsNone(self.store.work_last("tv:A"))
        self.assertEqual(self.store.history(), [])

    def test_record_episode_updates_video_work_and_history(self) -> None:
        self.store.record_episode(
            "tv:A", "作品 A", "D:/anime/A/01.mkv", "第01话", when=100.0
        )
        self.assertEqual(self.store.work_last("tv:A")["episode_label"], "第01话")
        self.assertEqual(self.store.work_last("tv:A")["position_ms"], 0)
        self.assertEqual(len(self.store.history()), 1)
        self.assertEqual(self.store.history()[0]["title"], "作品 A")

        # 进度更新同时同步到 videos / works / history
        self.store.update_progress("D:/anime/A/01.mkv", 61_000, 1_440_000, when=110.0)
        self.assertEqual(self.store.video_position("D:/anime/A/01.mkv"), 61_000)
        self.assertEqual(self.store.video_duration("D:/anime/A/01.mkv"), 1_440_000)
        last = self.store.work_last("tv:A")
        self.assertEqual((last["position_ms"], last["duration_ms"]), (61_000, 1_440_000))
        hist = self.store.history()[0]
        self.assertEqual((hist["position_ms"], hist["duration_ms"]), (61_000, 1_440_000))

    def test_record_new_episode_keeps_old_video_progress_and_reorders_history(self) -> None:
        self.store.record_episode("tv:A", "作品 A", "A/01.mkv", "第01话", when=100.0)
        self.store.update_progress("A/01.mkv", 30_000, 1_440_000, when=110.0)
        self.store.record_episode("tv:B", "作品 B", "B/01.mkv", "第01话", when=120.0)
        self.assertEqual([e["work_id"] for e in self.store.history()], ["tv:B", "tv:A"])
        # 同一部作品看下一集：历史只有一条并移到最前
        self.store.record_episode("tv:A", "作品 A", "A/02.mkv", "第02话", when=130.0)
        self.assertEqual([e["work_id"] for e in self.store.history()], ["tv:A", "tv:B"])
        self.assertEqual(self.store.history()[0]["episode_label"], "第02话")
        # 作品 A 第 1 集的视频进度仍保留
        self.assertEqual(self.store.video_position("A/01.mkv"), 30_000)
        # 第 2 集还没有进度
        self.assertEqual(self.store.video_position("A/02.mkv"), 0)
        self.assertEqual(self.store.work_last("tv:A")["episode_label"], "第02话")

    def test_resume_position_is_preserved_when_reopening_episode(self) -> None:
        self.store.record_episode("tv:A", "作品 A", "A/01.mkv", "第01话", when=100.0)
        self.store.update_progress("A/01.mkv", 42_000, 1_440_000, when=110.0)
        self.store.record_episode("tv:A", "作品 A", "A/01.mkv", "第01话", when=200.0)
        self.assertEqual(self.store.work_last("tv:A")["position_ms"], 42_000)
        self.assertEqual(self.store.video_position("A/01.mkv"), 42_000)

    def test_history_limited_and_one_per_work(self) -> None:
        for index in range(watch.HISTORY_LIMIT + 5):
            self.store.record_episode(
                f"tv:{index}", f"作品 {index}", f"W{index}/01.mkv", "第01话", when=index
            )
        history = self.store.history()
        self.assertEqual(len(history), watch.HISTORY_LIMIT)
        self.assertEqual(history[0]["work_id"], f"tv:{watch.HISTORY_LIMIT + 4}")
        self.assertEqual(len({item["work_id"] for item in history}), watch.HISTORY_LIMIT)

    def test_save_and_reload_roundtrip_with_relative_and_case_paths(self) -> None:
        self.store.record_episode("tv:A", "作品 A", r"D:\Anime\A\01.MKV", "第03话", when=1.0)
        self.store.update_progress(r"d:\anime\a\01.mkv", 12_345, 60_000, when=2.0)
        self.assertTrue(self.store.flush())
        self.assertFalse(self.store.dirty)

        loaded = watch.WatchStore(self.path)
        self.assertEqual(loaded.video_position(r"D:/Anime/A/01.mkv"), 12_345)
        self.assertEqual(loaded.video_duration(r"D:/Anime/A/01.mkv"), 60_000)
        last = loaded.work_last("tv:A")
        self.assertEqual(last["episode_label"], "第03话")
        self.assertEqual(last["position_ms"], 12_345)
        self.assertEqual(len(loaded.history()), 1)

    def test_corrupt_file_falls_back_to_empty(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        store = watch.WatchStore(self.path)
        self.assertEqual(store.history(), [])
        self.assertEqual(store.video_position("x.mkv"), 0)

    def test_progress_clamped_to_duration_and_zero_on_finish(self) -> None:
        self.store.update_progress("a.mkv", 999_000, 60_000, when=1.0)
        self.assertEqual(self.store.video_position("a.mkv"), 60_000)
        self.store.clear_progress("a.mkv")
        self.assertEqual(self.store.video_position("a.mkv"), 0)
        self.assertEqual(self.store.video_duration("a.mkv"), 60_000)

    def test_flush_failure_does_not_raise(self) -> None:
        # 把目标路径变成目录，写文件必然失败
        bad_dir = Path(self.tmp.name) / "blocked"
        bad_dir.mkdir()
        store = watch.WatchStore(bad_dir)
        store.update_progress("a.mkv", 1000, 2000)
        self.assertFalse(store.flush())
        self.assertTrue(store.dirty)

    def test_normalize_history_limit_bounds_and_bad_values(self) -> None:
        self.assertEqual(watch.normalize_history_limit(50), 50)
        self.assertEqual(watch.normalize_history_limit(0), watch.HISTORY_LIMIT_MIN)
        self.assertEqual(watch.normalize_history_limit(99999), watch.HISTORY_LIMIT_MAX)
        self.assertEqual(watch.normalize_history_limit("abc"), watch.HISTORY_LIMIT)
        self.assertEqual(watch.normalize_history_limit(None, 30), 30)
        self.assertEqual(watch.normalize_history_limit("120"), 120)

    def test_configure_shrinks_history_immediately(self) -> None:
        store = watch.WatchStore(self.path, history_limit=10)
        for index in range(6):
            store.record_episode(
                f"tv:{index}", f"作品 {index}", f"W{index}/01.mkv", "第01话", when=index
            )
        store.dirty = False
        store.configure(history_limit=3)
        self.assertEqual(store.history_limit, 3)
        self.assertEqual(len(store.history()), 3)
        self.assertEqual([e["work_id"] for e in store.history()], ["tv:5", "tv:4", "tv:3"])
        self.assertTrue(store.dirty)
        store.flush()
        reloaded = watch.WatchStore(self.path, history_limit=3)
        self.assertEqual([e["work_id"] for e in reloaded.history()], ["tv:5", "tv:4", "tv:3"])

    def test_save_history_disabled_stops_history_but_keeps_progress(self) -> None:
        self.store.record_episode("tv:A", "作品 A", "A/01.mkv", "第01话", when=10.0)
        self.store.update_progress("A/01.mkv", 1000, 60_000, when=11.0)
        self.store.configure(save_history=False)
        # 关闭后：新作品不进历史，已有历史条目的进度也不再更新
        self.store.record_episode("tv:B", "作品 B", "B/01.mkv", "第01话", when=20.0)
        self.store.update_progress("A/01.mkv", 30_000, 60_000, when=21.0)
        self.assertEqual([e["work_id"] for e in self.store.history()], ["tv:A"])
        self.assertEqual(self.store.history()[0]["position_ms"], 1000)
        # 播放进度与作品上次播放集数照常记录（续播不受影响）
        self.assertEqual(self.store.video_position("A/01.mkv"), 30_000)
        self.assertEqual(self.store.work_last("tv:B")["episode_label"], "第01话")
        self.assertEqual(self.store.work_last("tv:A")["position_ms"], 30_000)
        # 重新开启后恢复记录历史
        self.store.configure(save_history=True)
        self.store.record_episode("tv:C", "作品 C", "C/01.mkv", "第01话", when=30.0)
        self.assertEqual([e["work_id"] for e in self.store.history()], ["tv:C", "tv:A"])

    def test_construction_options_apply(self) -> None:
        for index in range(8):
            self.store.record_episode(
                f"tv:{index}", f"作品 {index}", f"W{index}/01.mkv", "第01话", when=index
            )
        self.store.flush()
        store = watch.WatchStore(self.path, save_history=False, history_limit=5)
        self.assertEqual(len(store.history()), 5)
        self.assertFalse(store.save_history)
        store.record_episode("tv:new", "作品 new", "N/01.mkv", "第01话", when=99.0)
        self.assertEqual(store.history()[0]["work_id"], "tv:7")
        self.assertEqual(store.work_last("tv:new")["episode_label"], "第01话")


if __name__ == "__main__":
    unittest.main()
