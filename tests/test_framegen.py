"""内置播放器实时补帧（模式 / 帧节奏 / 实时指标）纯逻辑测试，不依赖 Qt。"""

from __future__ import annotations

import unittest

from minxi.core import framegen


class FrameGenModeTest(unittest.TestCase):
    def test_modes_order_and_default(self) -> None:
        self.assertEqual(
            framegen.MODES,
            (("off", "禁用"), ("blend", "混合"), ("flow", "光流")),
        )
        self.assertEqual(framegen.DEFAULT_MODE, "off")
        self.assertEqual(framegen.FPS_OPTIONS, (60, 90, 120))
        self.assertEqual(framegen.DEFAULT_FPS, 60)

    def test_normalize_mode_aliases(self) -> None:
        for raw in ("off", "disable", "", None, "0", 0, "禁用", "关闭"):
            self.assertEqual(framegen.normalize_mode(raw), "off", raw)
        for raw in ("blend", "mix", "fast", "1", 1, "混合", "平滑"):
            self.assertEqual(framegen.normalize_mode(raw), "blend", raw)
        for raw in ("flow", "motion", "optical", "2", 2, "光流", "运动补偿", " FLOW "):
            self.assertEqual(framegen.normalize_mode(raw), "flow", raw)
        for raw in ("dlss", "rife", "-1", 9, [], object()):
            self.assertEqual(framegen.normalize_mode(raw), "off", raw)
        self.assertEqual(framegen.normalize_mode(True), "blend")
        self.assertFalse(framegen.normalize_mode(False) == "blend")

    def test_labels_index_enabled_describe(self) -> None:
        self.assertEqual(framegen.mode_label("off"), "禁用")
        self.assertEqual(framegen.mode_label("blend"), "混合")
        self.assertEqual(framegen.mode_label("flow"), "光流")
        self.assertEqual(framegen.mode_label("bad"), "禁用")
        self.assertEqual(framegen.mode_index("off"), 0)
        self.assertEqual(framegen.mode_index("blend"), 1)
        self.assertEqual(framegen.mode_index("flow"), 2)
        self.assertFalse(framegen.is_enabled("off"))
        self.assertTrue(framegen.is_enabled("blend"))
        self.assertTrue(framegen.is_enabled("flow"))
        self.assertIn("关闭", framegen.describe("off"))
        self.assertIn("混合", framegen.describe("blend", 90))
        self.assertIn("90 fps", framegen.describe("blend", 90))
        self.assertIn("光流", framegen.describe("flow"))
        self.assertIn("运动补偿", framegen.describe("flow"))
        self.assertIn("60 fps", framegen.describe("flow", "bad"))

    def test_normalize_fps(self) -> None:
        self.assertEqual(framegen.normalize_fps(60), 60)
        self.assertEqual(framegen.normalize_fps("90"), 90)
        self.assertEqual(framegen.normalize_fps(120), 120)
        for raw in (None, "", "abc", 0, 59, 75, 144, "-60", True, []):
            self.assertEqual(framegen.normalize_fps(raw), 60, raw)
        self.assertEqual(framegen.fps_label(90), "90 fps")


class FramePacerTest(unittest.TestCase):
    def test_first_frame_has_no_pair_then_pairs(self) -> None:
        pacer = framegen.FramePacer(60)
        first = pacer.push_frame(0, 10.0)
        self.assertFalse(first.paired)
        self.assertFalse(first.passthrough)
        self.assertFalse(first.reset)
        self.assertFalse(pacer.has_pair)

        second = pacer.push_frame(41_667, 10.0 + 1 / 24)
        self.assertTrue(second.paired)
        self.assertFalse(second.passthrough)
        self.assertFalse(second.reset)
        self.assertAlmostEqual(second.interval_ms, 41.667, places=2)
        self.assertTrue(pacer.has_pair)
        self.assertFalse(pacer.is_passthrough)

    def test_phase_and_poll_dedupe(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 10.0)
        t0 = 10.0 + 1 / 24  # B 帧到达时刻，配对从此刻开始
        pacer.push_frame(41_667, t0)
        dt = 1 / 24
        self.assertAlmostEqual(pacer.phase(t0), 0.0, places=3)
        self.assertAlmostEqual(pacer.phase(t0 + dt * 0.5), 0.5, places=2)
        self.assertAlmostEqual(pacer.phase(t0 + dt * 2), 1.0, places=3)

        # 节拍比目标帧率密时：相位推进不足半个目标帧间隔就不重绘
        self.assertEqual(pacer.poll(t0), 0.0)
        self.assertIsNone(pacer.poll(t0 + dt * 0.08))
        mid = pacer.poll(t0 + dt * 0.30)
        self.assertIsNotNone(mid)
        self.assertAlmostEqual(mid, 0.30, places=2)
        self.assertIsNone(pacer.poll(t0 + dt * 0.34))

        # 到达尾部画一次，之后保持阶段不再重复绘制
        tail = pacer.poll(t0 + dt * 1.5)
        self.assertEqual(tail, 1.0)
        self.assertIsNone(pacer.poll(t0 + dt * 2.5))

    def test_poll_resets_for_new_pair(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)
        self.assertEqual(pacer.poll(1 / 24), 0.0)
        self.assertEqual(pacer.poll(1 / 24 + 0.05), 1.0)
        # 下一帧到来形成新配对，即使相位从 0 开始也要画第一帧
        pacer.push_frame(83_334, 2 / 24)
        self.assertEqual(pacer.poll(2 / 24), 0.0)

    def test_passthrough_when_source_already_fast_enough(self) -> None:
        # 60fps 源 → 60fps 目标：直通，不插帧
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        res = pacer.push_frame(16_667, 1 / 60)
        self.assertTrue(res.paired)
        self.assertTrue(res.passthrough)
        self.assertFalse(pacer.has_pair)
        self.assertTrue(pacer.is_passthrough)
        self.assertIsNone(pacer.poll(1 / 60 + 0.005))

        # 120fps 源 → 60fps 目标同样直通
        pacer2 = framegen.FramePacer(60)
        pacer2.push_frame(0, 0.0)
        res2 = pacer2.push_frame(8_333, 1 / 120)
        self.assertTrue(res2.passthrough)

        # 24fps 源 → 60fps 目标需要插帧
        pacer3 = framegen.FramePacer(60)
        pacer3.push_frame(0, 0.0)
        res3 = pacer3.push_frame(41_667, 1 / 24)
        self.assertFalse(res3.passthrough)
        self.assertTrue(pacer3.has_pair)

    def test_passthrough_depends_on_playback_rate_and_target(self) -> None:
        # 24fps 源 2 倍速：实际到达间隔约 20.8ms，仍慢于 60fps 目标（16.7ms）→ 继续补帧
        pacer = framegen.FramePacer(60, rate=2.0)
        pacer.push_frame(0, 0.0)
        res = pacer.push_frame(41_667, 1 / 48)
        self.assertFalse(res.passthrough)
        self.assertTrue(pacer.has_pair)
        # 配对展示时长按倍速折算：41.7ms / 2 = 20.8ms
        self.assertAlmostEqual(pacer.snapshot().latency_ms, 20.833, places=2)

        # 24fps 源 3 倍速：到达间隔 13.9ms 已快于 60fps 目标 → 直通
        pacer2 = framegen.FramePacer(60, rate=3.0)
        pacer2.push_frame(0, 0.0)
        res2 = pacer2.push_frame(41_667, 1 / 72)
        self.assertTrue(res2.passthrough)

        # 120fps 目标下 24fps 源仍要补帧
        pacer3 = framegen.FramePacer(120)
        pacer3.push_frame(0, 0.0)
        res3 = pacer3.push_frame(41_667, 1 / 24)
        self.assertFalse(res3.passthrough)
        self.assertTrue(pacer3.has_pair)

    def test_discontinuity_resets_pair(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)
        self.assertTrue(pacer.has_pair)
        jump = pacer.push_frame(41_667 + framegen.PAIR_JUMP_US + 1, 2.0)
        self.assertTrue(jump.reset)
        self.assertFalse(jump.paired)
        self.assertFalse(pacer.has_pair)
        # 跳变帧成为新起点，下一帧重新配对
        after = pacer.push_frame(41_667 + framegen.PAIR_JUMP_US + 1 + 41_667, 2.0 + 1 / 24)
        self.assertTrue(after.paired)
        self.assertTrue(pacer.has_pair)
        # 时间戳回退同样重置
        back = pacer.push_frame(0, 3.0)
        self.assertTrue(back.reset)
        self.assertFalse(pacer.has_pair)

    def test_missing_pts_falls_back_to_estimate(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(None, 0.0)
        res = pacer.push_frame(None, 1 / 24)
        self.assertTrue(res.paired)
        self.assertFalse(res.reset)
        self.assertAlmostEqual(res.interval_ms, framegen.DEFAULT_FRAME_US / 1000.0, places=2)
        # 全 0 时间戳（部分后端给不出 PTS）：视为重复帧，不配对也不崩溃
        pacer2 = framegen.FramePacer(60)
        pacer2.push_frame(0, 0.0)
        dup = pacer2.push_frame(0, 1 / 24)
        self.assertFalse(dup.paired)
        self.assertFalse(dup.reset)
        self.assertFalse(pacer2.has_pair)

    def test_duplicate_pts_keeps_current_pair(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)
        dup = pacer.push_frame(41_667, 2 / 24)
        self.assertFalse(dup.paired)
        self.assertFalse(dup.reset)
        # 当前配对状态未被破坏
        self.assertTrue(pacer.has_pair)

    def test_late_pair_counting(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)  # 第一个配对
        pacer.poll(1 / 24)  # 只画了开头
        # 还没播到尾部就来下一帧 → 记一次晚到
        pacer.push_frame(83_334, 2 / 24)
        self.assertEqual(pacer.snapshot().late_pairs, 1)
        # 正常播到尾部后再来新帧 → 不再增加
        pacer.poll(2 / 24 + 0.05)
        pacer.push_frame(125_001, 3 / 24)
        self.assertEqual(pacer.snapshot().late_pairs, 1)

    def test_stats_track_rates_and_latency(self) -> None:
        pacer = framegen.FramePacer(60)
        frame_dt = 1 / 24
        tick_dt = 1 / 60
        t = 0.0
        next_frame = 0.0
        index = 0
        while t <= 0.5:
            if t + 1e-9 >= next_frame:
                pacer.push_frame(int(round(index * 41_667)), t)
                index += 1
                next_frame += frame_dt
            pacer.poll(t)
            t += tick_dt
        stats = pacer.snapshot()
        self.assertEqual(stats.target_fps, 60)
        self.assertAlmostEqual(stats.input_fps, 24.0, delta=2.5)
        self.assertGreater(stats.output_fps, 40.0)
        self.assertLessEqual(stats.output_fps, 70.0)
        self.assertGreater(stats.synthesized, 3)
        self.assertGreater(stats.drawn, stats.synthesized)
        self.assertEqual(stats.buffered, 1)
        self.assertAlmostEqual(stats.latency_ms, 41.667, delta=2.0)
        self.assertFalse(stats.passthrough)

    def test_set_rate_and_target_fps(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)
        pacer.poll(1 / 24 + 0.02)
        pacer.set_rate(2.0)
        self.assertEqual(pacer.rate, 2.0)
        # 倍速变化不丢当前配对，下一个配对按新倍速折算
        self.assertTrue(pacer.has_pair)
        pacer.push_frame(83_334, 2 / 24)
        self.assertAlmostEqual(pacer.snapshot().latency_ms, (1 / 24) / 2.0 * 1000.0, places=1)
        # 目标帧率变化会重置配对
        pacer.set_target_fps(90)
        self.assertEqual(pacer.target_fps, 90)
        self.assertFalse(pacer.has_pair)

    def test_reset_clears_state_and_stats(self) -> None:
        pacer = framegen.FramePacer(60)
        pacer.push_frame(0, 0.0)
        pacer.push_frame(41_667, 1 / 24)
        pacer.poll(1 / 24 + 0.03)
        self.assertGreater(pacer.snapshot().drawn, 0)
        pacer.reset()
        self.assertFalse(pacer.has_pair)
        stats = pacer.snapshot()
        self.assertEqual(stats.drawn, 0)
        self.assertEqual(stats.synthesized, 0)
        self.assertEqual(stats.late_pairs, 0)
        self.assertEqual(stats.buffered, 0)
        self.assertEqual(stats.latency_ms, 0.0)
        self.assertEqual(stats.input_fps, 0.0)
        # 重置后第一帧重新当起点
        first = pacer.push_frame(1000, 5.0)
        self.assertFalse(first.paired)


if __name__ == "__main__":
    unittest.main()
