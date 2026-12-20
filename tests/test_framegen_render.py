"""补帧渲染层的静态接线测试（不创建 Qt 应用 / 不需要 OpenGL 上下文）。

GLSL 只在真实显卡上编译，这里检查着色器链用到的每个 uniform 都确实声明在
对应源码里，以及软件回退控件暴露了播放器调度需要的接口——这类接线错误在
离屏 CI 里编译不出来，但一上真机就会黑屏。
"""

from __future__ import annotations

import unittest

from minxi.core import framegen
from minxi.gui import superres_render as render


class FrameGenShaderWiringTest(unittest.TestCase):
    def test_all_shaders_are_glsl330_fullscreen_passes(self) -> None:
        sources = {
            "blit": render._BLIT_SHADER,
            "blend": render._BLEND_SHADER,
            "luma_down": render._LUMA_DOWN_SHADER,
            "flow_coarse": render._FLOW_COARSE_SHADER,
            "flow_refine": render._FLOW_REFINE_SHADER,
            "flow_pack": render._FLOW_PACK_SHADER,
            "flow_interp": render._FLOW_INTERP_SHADER,
        }
        self.assertEqual(
            set(sources),
            {"blit", "blend", "luma_down", "flow_coarse",
             "flow_refine", "flow_pack", "flow_interp"},
        )
        for name, source in sources.items():
            with self.subTest(shader=name):
                self.assertTrue(source.startswith("#version 330 core"))
                self.assertIn("in vec2 vUv;", source)
                self.assertIn("out vec4 fragColor;", source)
                self.assertIn("void main()", source)

    def test_draw_multi_uniforms_match_shader_declarations(self) -> None:
        """_compute_flow / _render_interp 传进去的 uniform 必须真的存在。"""
        cases = [
            (render._LUMA_DOWN_SHADER, ("uTex", "uTexSize", "uScale")),
            (render._FLOW_COARSE_SHADER,
             ("uLumaA", "uLumaB", "uLumaSize", "uFlowRange", "uScale")),
            (render._FLOW_REFINE_SHADER,
             ("uLumaA", "uLumaB", "uCoarse", "uLumaSize", "uFlowRange", "uScale")),
            (render._FLOW_PACK_SHADER,
             ("uFwd", "uBwd", "uFlowTexel", "uFlowRange")),
            (render._FLOW_INTERP_SHADER,
             ("uTexA", "uTexB", "uFlow", "uTexSize", "uPhase", "uFlowRange")),
            (render._BLEND_SHADER, ("uTexA", "uTexB", "uPhase")),
            (render._BLIT_SHADER, ("uTex", "uTexSize", "uFlip")),
        ]
        for source, names in cases:
            for name in names:
                with self.subTest(uniform=name):
                    self.assertRegex(source, rf"uniform\s+\w+\s+{name}\s*;")

    def test_flow_range_covers_search_window(self) -> None:
        # 粗层 ±4 像素 × 8 = ±32，细层 ±1 像素 × 4 = 再 ±4，编码范围要装得下
        coarse = 4 * 8
        refine = 1 * 4
        self.assertGreaterEqual(framegen.FLOW_RANGE, coarse + refine)
        self.assertIn("uFlowRange", render._FLOW_COARSE_SHADER)
        self.assertIn("uFlowRange", render._FLOW_REFINE_SHADER)
        self.assertIn("uFlowRange", render._FLOW_INTERP_SHADER)

    def test_software_backend_exposes_pacer_api(self) -> None:
        for name in ("set_interp_mode", "set_frame", "set_pair", "set_phase",
                     "clear_pair", "clear"):
            with self.subTest(method=name):
                self.assertTrue(callable(getattr(render.SoftwareVideoWidget, name, None)))

    def test_surface_exposes_pacer_api(self) -> None:
        for name in ("set_interp_mode", "set_pair", "set_phase", "clear_pair",
                     "interp_frames", "flow_frames"):
            with self.subTest(method=name):
                self.assertTrue(callable(getattr(render.SuperResolutionSurface, name, None)))

    def test_gl_widget_exposes_pacer_api_when_available(self) -> None:
        if render.GLVideoWidget is None:
            self.skipTest("当前环境缺少 QtOpenGLWidgets")
        for name in ("set_interp_mode", "set_pair", "set_phase", "clear_pair",
                     "_compute_flow", "_render_interp", "_draw_multi",
                     "_ensure_fg_fbos"):
            with self.subTest(method=name):
                self.assertTrue(callable(getattr(render.GLVideoWidget, name, None)))


if __name__ == "__main__":
    unittest.main()
