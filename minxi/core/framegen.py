"""内置播放器的实时补帧：模式、帧节奏（pacing）与实时指标。

参考社区把 DLSS 帧生成接入实时播放的几条路径（mpv + VapourSynth 插件、
Magpie 窗口覆盖层等）总结出的实时约束：补帧要等下一帧来配对，会引入配对等待；
必须用低延迟、最新优先的缓冲，按显示节奏输出并设上限，同时监控处理速度、缓冲
深度、丢帧与音画同步——否则会出现音画不同步、卡顿或延迟越积越大。

本项目内置播放器基于 QtMultimedia + OpenGL，无法直接调用 DLSS FG（需要
NVIDIA 显卡与游戏引擎提供的运动矢量），因此把同样的约束落到 GPU 着色器补帧上：

- **模式**：禁用 / 混合（相邻两帧按相位线性混合，最快，也用于无 OpenGL 的
  CPU 回退）/ 光流（GPU 在低分辨率上双向搜索运动向量，再做运动补偿插帧，
  平移镜头下比混合清晰得多）；
- **帧节奏** ``FramePacer``：解码帧带 PTS 到达，新帧到达即与上一帧组成
  (A, B) 配对；以到达时刻为起点、以该配对的展示时长（按播放倍速折算）为跨度，
  按目标帧率轮询相位 ``phase ∈ [0, 1]``。新帧直接替换旧配对（最新优先、
  不排队），事件循环或 GPU 处理不过来时相位直接跳到当前时刻，延迟不会累积；
- **直通**：源帧到达间隔已经短于目标帧间隔时不再插帧，直接显示源帧——避免
  60fps 视频补到 60fps 既白费 GPU 又平白多出一帧延迟；
- **配对等待延迟**：画面总是比声音晚约一个源帧间隔（要等到 B 帧才能合成
  A→B 之间的中间帧），这是实时补帧的主要延迟来源，在 ``PacerStats`` 里如实
  报告；界面把它写进按钮提示，播放仍以音频为主时钟；
- **实时指标**：输入 / 输出帧率、已合成帧数、晚到配对（上一个配对还没播到
  尾部就有新帧到来，意味着丢了中间帧）、缓冲深度（最新优先恒为 0~1 帧）、
  估算延迟，供界面提示与测试使用。

纯逻辑，不依赖 Qt；GLSL 着色器与渲染控件在 ``minxi.gui.superres_render``。
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, NamedTuple

MODE_OFF = "off"
MODE_BLEND = "blend"
MODE_FLOW = "flow"

MODES: tuple[tuple[str, str], ...] = (
    (MODE_OFF, "禁用"),
    (MODE_BLEND, "混合"),
    (MODE_FLOW, "光流"),
)
DEFAULT_MODE = MODE_OFF

# 目标输出帧率档位（显示节奏按它走；源帧率已达标时自动直通）
FPS_OPTIONS: tuple[int, ...] = (60, 90, 120)
DEFAULT_FPS = 60

# PTS 跳变超过这个值视为拖动 / 切段：丢弃旧配对，从当前帧重新开始
PAIR_JUMP_US = 300_000
# 源帧间隔的兜底估计与合理范围（QVideoSink 帧的时间戳缺失 / 乱跳时用）
DEFAULT_FRAME_US = 41_667  # 24 fps
MIN_FRAME_US = 4_000
MAX_FRAME_US = 250_000
# 实际到达间隔 <= 目标帧间隔 × 该比例时直通（源帧率已经够高，不插帧；留 2% 抖动容差）
PASSTHROUGH_RATIO = 1.02

# 运动向量（全分辨率像素）编码到 RGBA8 纹理时的范围：[-FLOW_RANGE, +FLOW_RANGE]
FLOW_RANGE = 64.0
# 判定「上一个配对没播到尾部」的相位阈值
TAIL_PHASE = 0.75

_ALIASES = {
    "": MODE_OFF,
    "off": MODE_OFF,
    "disable": MODE_OFF,
    "disabled": MODE_OFF,
    "none": MODE_OFF,
    "0": MODE_OFF,
    "禁用": MODE_OFF,
    "关闭": MODE_OFF,
    "blend": MODE_BLEND,
    "mix": MODE_BLEND,
    "fast": MODE_BLEND,
    "linear": MODE_BLEND,
    "1": MODE_BLEND,
    "混合": MODE_BLEND,
    "平滑": MODE_BLEND,
    "flow": MODE_FLOW,
    "motion": MODE_FLOW,
    "optical": MODE_FLOW,
    "2": MODE_FLOW,
    "光流": MODE_FLOW,
    "运动补偿": MODE_FLOW,
}


def normalize_mode(value: object) -> str:
    """把配置值 / 中文标签 / 序号统一成 off / blend / flow。"""
    if value is None:
        return DEFAULT_MODE
    if isinstance(value, bool):
        return MODE_BLEND if value else MODE_OFF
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


def normalize_fps(value: object) -> int:
    """把目标帧率收敛到 60 / 90 / 120，缺省或坏值回落 60。"""
    if value is None or isinstance(value, bool):
        return DEFAULT_FPS
    try:
        fps = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_FPS
    return fps if fps in FPS_OPTIONS else DEFAULT_FPS


def fps_label(fps: object) -> str:
    return f"{normalize_fps(fps)} fps"


def describe(mode: object, target_fps: object = DEFAULT_FPS) -> str:
    """一句话说明当前补帧配置（控制台 / 提示用）。"""
    key = normalize_mode(mode)
    fps = normalize_fps(target_fps)
    if key == MODE_OFF:
        return "补帧已关闭"
    label = mode_label(key)
    if key == MODE_BLEND:
        return f"补帧：{label}（相邻两帧线性混合，目标 {fps} fps）"
    return f"补帧：{label}（GPU 双向运动估计 + 运动补偿，目标 {fps} fps）"


class PushResult(NamedTuple):
    """一帧源画面送入 ``FramePacer.push_frame`` 后的结论。"""

    # 与上一帧组成了有效配对（新的一段 A→B）
    paired: bool
    # 源帧已经够密（或尚未形成可插帧的配对）：直接显示当前帧，不要插帧
    passthrough: bool
    # 这一帧与上一帧的媒体时间间隔（毫秒）
    interval_ms: float
    # 时间戳回退 / 大跳变，视为拖动或切段，旧配对已丢弃
    reset: bool


@dataclass
class PacerStats:
    target_fps: int = DEFAULT_FPS
    input_fps: float = 0.0
    output_fps: float = 0.0
    drawn: int = 0
    synthesized: int = 0
    late_pairs: int = 0
    buffered: int = 0
    latency_ms: float = 0.0
    passthrough: bool = False


class FramePacer:
    """实时补帧的帧节奏：配对、相位、直通判定与统计（纯逻辑，可注入时钟）。

    用法::

        pacer = FramePacer(60)
        pacer.push_frame(pts_us, now)     # 每个 QVideoFrame 到达时
        phase = pacer.poll(now)           # 每个显示节拍（QTimer）轮询，None 表示不必重绘
        stats = pacer.snapshot(now)
    """

    def __init__(
        self,
        target_fps: object = DEFAULT_FPS,
        rate: float = 1.0,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._target_fps = normalize_fps(target_fps)
        self._rate = max(0.05, float(rate or 1.0))
        self._clock = clock or time.monotonic
        self.reset()

    # ---- 配置 ----
    @property
    def target_fps(self) -> int:
        return self._target_fps

    @property
    def rate(self) -> float:
        return self._rate

    def set_target_fps(self, target_fps: object) -> None:
        fps = normalize_fps(target_fps)
        if fps != self._target_fps:
            self._target_fps = fps
            self.reset()

    def set_rate(self, rate: float) -> None:
        try:
            value = float(rate)
        except (TypeError, ValueError):
            return
        if value > 0.05:
            self._rate = value

    def reset(self) -> None:
        """清空配对与统计（切集 / 拖动 / 暂停恢复 / 关闭补帧时调用）。"""
        self._has_frame = False
        self._cur_pts = 0
        self._est_us = DEFAULT_FRAME_US
        self._pair_active = False
        self._passthrough = False
        self._pair_start: float | None = None
        self._pair_dt = 0.0
        self._last_phase = -1.0
        self._interval_ms = 0.0
        self._in_times: deque[float] = deque(maxlen=60)
        self._out_times: deque[float] = deque(maxlen=180)
        self._drawn = 0
        self._synthesized = 0
        self._late_pairs = 0

    # ---- 查询 ----
    @property
    def has_pair(self) -> bool:
        return bool(self._pair_active and not self._passthrough)

    @property
    def is_passthrough(self) -> bool:
        return bool(self._pair_active and self._passthrough)

    def _phase_at(self, now: float) -> float:
        if not self._pair_active or self._passthrough or self._pair_start is None:
            return 1.0 if self._pair_active else 0.0
        if self._pair_dt <= 0.0:
            return 1.0
        return max(0.0, min(1.0, (now - self._pair_start) / self._pair_dt))

    def phase(self, now: float | None = None) -> float:
        """当前应显示的相位（0 = A 帧，1 = B 帧）。"""
        if now is None:
            now = self._clock()
        return self._phase_at(float(now))

    # ---- 输入：源帧到达 ----
    def push_frame(
        self, pts_us: int | None, now: float | None = None
    ) -> PushResult:
        """送入一个源帧的时间戳（微秒）与到达时刻（秒）。

        PTS 缺失（None / 负数）时按估计帧间隔外推；PTS 回退或跳变超过
        ``PAIR_JUMP_US`` 视为拖动 / 切段并重置配对。
        """
        if now is None:
            now = self._clock()
        now = float(now)
        self._in_times.append(now)
        pts = -1
        if pts_us is not None:
            try:
                pts = int(pts_us)
            except (TypeError, ValueError):
                pts = -1

        if not self._has_frame:
            self._has_frame = True
            self._cur_pts = pts if pts >= 0 else 0
            self._pair_active = False
            self._passthrough = False
            self._pair_start = now
            self._last_phase = -1.0
            self._interval_ms = self._est_us / 1000.0
            return PushResult(False, False, self._interval_ms, False)

        if pts < 0:
            pts = self._cur_pts + self._est_us

        delta = pts - self._cur_pts
        if delta < 0 or delta > PAIR_JUMP_US:
            # 拖动 / 切段：当前帧成为新的起点，等下一帧再配对
            self._cur_pts = pts
            self._pair_active = False
            self._passthrough = False
            self._pair_start = now
            self._last_phase = -1.0
            self._interval_ms = self._est_us / 1000.0
            return PushResult(False, False, self._interval_ms, True)

        if delta == 0:
            # 重复时间戳：不形成配对，也不破坏当前配对状态
            return PushResult(False, self._passthrough, self._interval_ms, False)

        delta = max(MIN_FRAME_US, min(MAX_FRAME_US, delta))
        self._est_us = int(round(self._est_us * 0.75 + delta * 0.25))

        # 旧配对还没播到尾部就来了新帧：记一次晚到（丢了中间帧）
        if self._pair_active and not self._passthrough:
            if self._last_phase < TAIL_PHASE:
                self._late_pairs += 1

        self._cur_pts = pts
        self._interval_ms = delta / 1000.0
        wall_dt = (delta / 1_000_000.0) / self._rate
        target_dt = 1.0 / max(1, self._target_fps)
        self._pair_active = True
        self._pair_start = now
        self._pair_dt = max(wall_dt, 1e-4)
        self._passthrough = wall_dt <= target_dt * PASSTHROUGH_RATIO
        self._last_phase = -1.0
        return PushResult(True, self._passthrough, self._interval_ms, False)

    # ---- 输出：显示节拍轮询 ----
    def poll(self, now: float | None = None) -> float | None:
        """显示节拍调用：需要重绘时返回相位，否则返回 None（避免无意义重绘）。

        去重阈值取半个目标帧间隔对应的相位步长：节拍比目标帧率密时不会重复出帧。
        """
        if now is None:
            now = self._clock()
        now = float(now)
        if not self.has_pair:
            return None
        phase = self._phase_at(now)
        target_dt = 1.0 / max(1, self._target_fps)
        min_step = (0.5 * target_dt) / max(self._pair_dt, 1e-4)
        draw = False
        if self._last_phase < 0.0:
            draw = True
        elif phase >= 1.0 and self._last_phase < 1.0:
            draw = True
        elif phase - self._last_phase >= min_step:
            draw = True
        if not draw:
            return None
        self._last_phase = phase
        self._drawn += 1
        self._out_times.append(now)
        if 0.02 < phase < 0.98:
            self._synthesized += 1
        return phase

    # ---- 实时指标 ----
    @staticmethod
    def _window_fps(times: deque[float]) -> float:
        if len(times) < 2:
            return 0.0
        span = times[-1] - times[0]
        if span <= 1e-6:
            return 0.0
        return (len(times) - 1) / span

    def snapshot(self, now: float | None = None) -> PacerStats:
        """当前实时指标：帧率、合成帧数、晚到配对、缓冲深度、估算延迟。"""
        _ = now  # 保留参数以便将来按时间窗口截断
        buffered = 1 if self.has_pair else 0
        latency_ms = self._pair_dt * 1000.0 if self.has_pair else 0.0
        return PacerStats(
            target_fps=self._target_fps,
            input_fps=self._window_fps(self._in_times),
            output_fps=self._window_fps(self._out_times),
            drawn=self._drawn,
            synthesized=self._synthesized,
            late_pairs=self._late_pairs,
            buffered=buffered,
            latency_ms=latency_ms,
            passthrough=self.is_passthrough,
        )
