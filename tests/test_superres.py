"""内置播放器超分辨率模式与管线规划测试（纯逻辑，不依赖 Qt）。"""

from __future__ import annotations

import unittest

from minxi.core import superres


class SuperResolutionModeTest(unittest.TestCase):
    def test_modes_match_piliplus_order(self) -> None:
        self.assertEqual(
            superres.MODES,
            (
                ("off", "禁用"),
                ("efficiency", "效率"),
                ("quality", "画质"),
            ),
        )
        self.assertEqual(superres.DEFAULT_MODE, "off")

    def test_normalize_aliases_and_bad_values(self) -> None:
        for raw in ("off", "disable", "disabled", "", None, "0", 0, "禁用", "关闭"):
            self.assertEqual(superres.normalize_mode(raw), "off", raw)
        for raw in ("efficiency", "fast", "1", 1, "效率"):
            self.assertEqual(superres.normalize_mode(raw), "efficiency", raw)
        for raw in ("quality", "high", "2", 2, "画质", "QUALITY", " 画质 "):
            self.assertEqual(superres.normalize_mode(raw), "quality", raw)
        for raw in ("ultra", "4k", "-1", 9, [], object()):
            self.assertEqual(superres.normalize_mode(raw), "off", raw)
        self.assertEqual(superres.normalize_mode(True), "efficiency")
        self.assertEqual(superres.normalize_mode(False), "off")

    def test_label_index_enabled_describe(self) -> None:
        self.assertEqual(superres.mode_label("off"), "禁用")
        self.assertEqual(superres.mode_label("efficiency"), "效率")
        self.assertEqual(superres.mode_label("quality"), "画质")
        self.assertEqual(superres.mode_label("bad"), "禁用")
        self.assertEqual(superres.mode_index("off"), 0)
        self.assertEqual(superres.mode_index("efficiency"), 1)
        self.assertEqual(superres.mode_index("quality"), 2)
        self.assertFalse(superres.is_enabled("off"))
        self.assertTrue(superres.is_enabled("efficiency"))
        self.assertTrue(superres.is_enabled("quality"))
        self.assertIn("关闭", superres.describe("off"))
        self.assertIn("效率", superres.describe("efficiency"))
        self.assertIn("Lanczos3", superres.describe("quality"))
        self.assertIn("双三次", superres.describe("efficiency"))

    def test_pipeline_stages_match_anime4k_chain(self) -> None:
        self.assertEqual(superres.pipeline_stages("off"), ())
        self.assertEqual(
            superres.pipeline_stages("efficiency"),
            ("clamp", "bicubic", "restore_fast"),
        )
        self.assertEqual(
            superres.pipeline_stages("quality"),
            ("clamp", "lanczos_h", "lanczos_v", "restore_quality"),
        )
        # 输出不大于源时跳过超采样放大（AutoDownscalePre 思路）
        self.assertEqual(
            superres.pipeline_stages("quality", upscale=False),
            ("clamp", "bicubic", "restore_quality"),
        )
        self.assertEqual(
            superres.pipeline_stages("efficiency", upscale=False),
            ("clamp", "bicubic", "restore_fast"),
        )

    def test_should_upscale(self) -> None:
        self.assertTrue(superres.should_upscale(320, 180, 960, 540))
        self.assertTrue(superres.should_upscale(1280, 720, 1920, 1080))
        self.assertFalse(superres.should_upscale(1920, 1080, 1280, 720))
        self.assertFalse(superres.should_upscale(1920, 1080, 1920, 1080))
        self.assertFalse(superres.should_upscale(0, 0, 1920, 1080))
        self.assertFalse(superres.should_upscale(1920, 1080, 0, 0))
        # 仅略大一点（<5%）不触发放大链，避免无意义的额外采样
        self.assertFalse(superres.should_upscale(1000, 1000, 1040, 1040))
        self.assertTrue(superres.should_upscale(1000, 1000, 1060, 1000))

    def test_restore_strength(self) -> None:
        self.assertEqual(superres.RESTORE_STRENGTH["off"], 0.0)
        self.assertGreater(
            superres.RESTORE_STRENGTH["quality"],
            superres.RESTORE_STRENGTH["efficiency"],
        )
        self.assertGreater(superres.RESTORE_STRENGTH["efficiency"], 0.0)


if __name__ == "__main__":
    unittest.main()
