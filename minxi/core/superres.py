"""内置播放器的超分辨率模式与管线规划。

原理参考 PiliPlus（bggRGjQaUbCoE/PiliPlus）：它在 mpv 上通过 ``glsl-shaders`` 挂载
Anime4K v4 着色器链——禁用时清空链，效率模式挂轻量链（Clamp_Highlights +
Restore_CNN_M/S + Upscale_CNN_x2_M/S + AutoDownscalePre x2/x4），画质模式挂完整链
（Clamp_Highlights + Restore_CNN_VL + Upscale_CNN_x2_VL + 自动降采样预处理 + x2_M）。

本项目的内置播放器基于 QtMultimedia + OpenGL，不依赖 mpv，因此把同样的管线落到
GPU 多通道片段着色器上：

1. ``clamp``：高光钳制 —— 取 5 点横向 + 5 点纵向亮度最大值，把像素亮度钳到不高于
   邻域最大值，消掉压缩振铃与线条两侧的白边光晕（对应 Clamp_Highlights）；
2. 放大 —— 效率用 Catmull-Rom 双三次 4×4 采样，画质用可分离 Lanczos3 6+6 采样；
   当输出尺寸不高于源视频时跳过超采样放大，只做高质量重采样 + 修复（对应
   AutoDownscalePre 的“输出不够大就不放大”思路）；
3. ``restore``：边缘自适应修复锐化 —— 效率做 3×3 轻度 unsharp mask，画质做
   3×3 + 5×5 双尺度 unsharp 并按邻域亮度 min/max 钳制防光晕（对应 Restore_CNN）。

纯逻辑（模式名 / 规范化 / 管线阶段 / 是否需要放大）放在这里，不依赖 Qt；
真正的 GLSL 着色器与渲染控件在 ``minxi.gui.superres_render``。
"""

from __future__ import annotations

MODE_OFF = "off"
MODE_EFFICIENCY = "efficiency"
MODE_QUALITY = "quality"

# 顺序与 PiliPlus 的 SuperResolutionType（禁用 / 效率 / 画质）一致
MODES: tuple[tuple[str, str], ...] = (
    (MODE_OFF, "禁用"),
    (MODE_EFFICIENCY, "效率"),
    (MODE_QUALITY, "画质"),
)
DEFAULT_MODE = MODE_OFF

_ALIASES = {
    "": MODE_OFF,
    "off": MODE_OFF,
    "disable": MODE_OFF,
    "disabled": MODE_OFF,
    "none": MODE_OFF,
    "0": MODE_OFF,
    "禁用": MODE_OFF,
    "关闭": MODE_OFF,
    "efficiency": MODE_EFFICIENCY,
    "efficient": MODE_EFFICIENCY,
    "fast": MODE_EFFICIENCY,
    "1": MODE_EFFICIENCY,
    "效率": MODE_EFFICIENCY,
    "quality": MODE_QUALITY,
    "high": MODE_QUALITY,
    "2": MODE_QUALITY,
    "画质": MODE_QUALITY,
}

# 每个模式的着色器阶段（供渲染器调度与测试断言）
PIPELINES: dict[str, tuple[str, ...]] = {
    MODE_OFF: (),
    MODE_EFFICIENCY: ("clamp", "bicubic", "restore_fast"),
    MODE_QUALITY: ("clamp", "lanczos_h", "lanczos_v", "restore_quality"),
}
DOWNSCALE_PIPELINES: dict[str, tuple[str, ...]] = {
    MODE_OFF: (),
    MODE_EFFICIENCY: ("clamp", "bicubic", "restore_fast"),
    # 输出不大于源时跳过 Lanczos 超采样放大链（AutoDownscalePre 思路）
    MODE_QUALITY: ("clamp", "bicubic", "restore_quality"),
}

# 修复锐化强度（与 Anime4K 的 Restore 层类似：画质更强，效率更克制）
RESTORE_STRENGTH: dict[str, float] = {
    MODE_OFF: 0.0,
    MODE_EFFICIENCY: 0.30,
    MODE_QUALITY: 0.58,
}


def normalize_mode(value: object) -> str:
    """把配置值 / 中文标签 / 序号统一成 off / efficiency / quality。"""
    if value is None:
        return DEFAULT_MODE
    if isinstance(value, bool):
        return MODE_EFFICIENCY if value else MODE_OFF
    if isinstance(value, int):
        if 0 <= value < len(MODES):
            return MODES[value][0]
        return DEFAULT_MODE
    text = str(value).strip().lower()
    return _ALIASES.get(text, DEFAULT_MODE)


def mode_label(mode: object) -> str:
    key = normalize_mode(mode)
    for value, label in MODES:
        if value == key:
            return label
    return MODES[0][1]


def mode_index(mode: object) -> int:
    key = normalize_mode(mode)
    for index, (value, _label) in enumerate(MODES):
        if value == key:
            return index
    return 0


def is_enabled(mode: object) -> bool:
    return normalize_mode(mode) != MODE_OFF


def pipeline_stages(mode: object, *, upscale: bool = True) -> tuple[str, ...]:
    key = normalize_mode(mode)
    table = PIPELINES if upscale else DOWNSCALE_PIPELINES
    return table.get(key, ())


def should_upscale(
    source_width: int,
    source_height: int,
    output_width: int,
    output_height: int,
) -> bool:
    """输出尺寸是否明显大于源视频（决定是否启用超采样放大链）。"""
    if source_width <= 0 or source_height <= 0:
        return False
    if output_width <= 0 or output_height <= 0:
        return False
    return (
        output_width > source_width * 1.05
        or output_height > source_height * 1.05
    )


def describe(mode: object) -> str:
    """一句话说明当前模式（控制台 / 提示用）。"""
    key = normalize_mode(mode)
    if key == MODE_OFF:
        return "超分辨率已关闭"
    label = mode_label(key)
    if key == MODE_EFFICIENCY:
        return f"超分辨率：{label}（高光钳制 → 双三次超采样 → 轻度边缘修复）"
    return f"超分辨率：{label}（高光钳制 → Lanczos3 超采样 → 双尺度边缘修复）"
