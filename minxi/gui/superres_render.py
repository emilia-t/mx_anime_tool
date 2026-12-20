"""内置播放器的 GPU 超分辨率渲染（受 PiliPlus / Anime4K 着色器链启发）。

QtMultimedia 解码出的每一帧经 ``QVideoSink`` 交给这里：

- 有 OpenGL 3.3 时用多通道片段着色器在 GPU 上实时处理：
  高光钳制（去光环）→ 超采样放大（效率：Catmull-Rom 双三次；画质：可分离
  Lanczos3）→ 边缘自适应修复锐化（按邻域 min/max 钳制防光晕）；
- 输出窗口不大于源视频时跳过超采样放大链，只保留高光钳制 + 重采样 + 修复
  （对应 PiliPlus 所用 Anime4K 的 AutoDownscalePre 思路）；
- 没有 OpenGL（如离屏环境 / 显卡驱动不可用）时退回 CPU 高质量缩放，
  功能仍可切换，只是没有着色器修复锐化。

着色器按 mpv 的 ``glsl-shaders`` 多通道模型拆分：每个阶段输出到独立 FBO，
下一阶段以纹理采样继续处理，最后写回屏幕。

同一套输出层还承载内置播放器的**实时补帧**（``core.framegen`` 负责帧节奏）：
- 混合：相邻两帧按相位线性混合；
- 光流：在 1/8 与 1/4 分辨率的亮度图上做双向块匹配，得到前后向运动向量
  （打包 + 3×3 离群抑制平滑），再按相位对 A / B 帧做运动补偿并混合，用双向
  一致性抑制遮挡区的错误扭曲；运动向量只在新配对到来时计算一次，相位推进时
  只重跑一趟全分辨率插值着色器；
- 插帧结果在源分辨率生成，之后可继续走超分链（钳制 → 超采样 → 修复）或直接
  呈现；没有 OpenGL 时退回 CPU 的两帧半透明叠加（仅混合）。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QSurfaceFormat
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from ..core import framegen
from ..core import superres

try:  # OpenGL 是可选的：缺 PySide6.QtOpenGLWidgets 时自动走 CPU 回退
    from PySide6.QtOpenGL import (
        QOpenGLFramebufferObject,
        QOpenGLFramebufferObjectFormat,
        QOpenGLShader,
        QOpenGLShaderProgram,
        QOpenGLTexture,
        QOpenGLVertexArrayObject,
    )
    from PySide6.QtOpenGLWidgets import QOpenGLWidget

    _GL_IMPORT_ERROR = ""
except Exception as exc:  # noqa: BLE001 - 缺模块或 DLL 缺失都退回 CPU
    QOpenGLFramebufferObject = None  # type: ignore[assignment]
    QOpenGLFramebufferObjectFormat = None  # type: ignore[assignment]
    QOpenGLShader = None  # type: ignore[assignment]
    QOpenGLShaderProgram = None  # type: ignore[assignment]
    QOpenGLTexture = None  # type: ignore[assignment]
    QOpenGLVertexArrayObject = None  # type: ignore[assignment]
    QOpenGLWidget = None  # type: ignore[assignment]
    _GL_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

# OpenGL 常量（避免依赖 PySide6 未导出的 GL 枚举）
_GL_TEXTURE_2D = 0x0DE1
_GL_TRIANGLES = 0x0004
_GL_COLOR_BUFFER_BIT = 0x4000
_GL_FRAMEBUFFER = 0x8D40
_GL_RGBA16F = 0x881A
_GL_RGBA8 = 0x8058
_GL_TEXTURE0 = 0x84C0

# 全屏三角形：不需要顶点缓冲，靠 gl_VertexID 生成覆盖整个视口的三角形
_VERTEX_SHADER = """#version 330 core
out vec2 vUv;
void main() {
    vec2 pos = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
    vUv = pos;
    gl_Position = vec4(pos * 2.0 - 1.0, 0.0, 1.0);
}
"""

# 阶段 1：Clamp_Highlights —— 取 5 点横向 + 5 点纵向邻域的最大亮度，把当前像素
# 亮度钳到不超过该最大值，保持色度不变，消掉线条/高对比边缘周围的压缩振铃。
_CLAMP_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uFlip;

float luma(vec4 c) { return dot(c.rgb, vec3(0.299, 0.587, 0.114)); }
vec4 tap(vec2 uv) { return texture(uTex, clamp(uv, vec2(0.0), vec2(1.0))); }

void main() {
    vec2 uv = vec2(vUv.x, mix(vUv.y, 1.0 - vUv.y, uFlip));
    vec2 px = 1.0 / max(uTexSize, vec2(1.0));
    vec4 c = tap(uv);
    float l = luma(c);
    float gmax = l;
    for (int i = -2; i <= 2; i++) {
        gmax = max(gmax, luma(tap(uv + vec2(float(i) * px.x, 0.0))));
        gmax = max(gmax, luma(tap(uv + vec2(0.0, float(i) * px.y))));
    }
    float nl = min(l, gmax);
    fragColor = vec4(clamp(c.rgb - vec3(l - nl), 0.0, 1.0), 1.0);
}
"""

# 阶段 2a：Catmull-Rom 双三次重采样（效率模式 / 非放大路径；4×4 共 16 次采样）
_BICUBIC_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;

float cr(float x) {
    x = abs(x);
    if (x < 1.0) return 1.5 * x * x * x - 2.5 * x * x + 1.0;
    if (x < 2.0) return -0.5 * x * x * x + 2.5 * x * x - 4.0 * x + 2.0;
    return 0.0;
}

void main() {
    vec2 size = max(uTexSize, vec2(1.0));
    vec2 pos = vUv * size - 0.5;
    vec2 base = floor(pos);
    vec2 f = pos - base;
    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    for (int j = -1; j <= 2; j++) {
        float wy = cr(float(j) - f.y);
        for (int i = -1; i <= 2; i++) {
            float wx = cr(float(i) - f.x);
            float w = wx * wy;
            vec2 uv = (base + vec2(float(i), float(j)) + 0.5) / size;
            acc += texture(uTex, clamp(uv, vec2(0.0), vec2(1.0))).rgb * w;
            wsum += w;
        }
    }
    fragColor = vec4(clamp(acc / max(wsum, 1e-5), 0.0, 1.0), 1.0);
}
"""

# 阶段 2b：可分离 Lanczos3 —— 水平 6 抽头
_LANCZOS_H_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;

float sinc(float x) {
    if (abs(x) < 1e-5) return 1.0;
    float a = x * 3.141592653589793;
    return sin(a) / a;
}
float lanczos3(float x) {
    if (abs(x) >= 3.0) return 0.0;
    return sinc(x) * sinc(x / 3.0);
}

void main() {
    vec2 size = max(uTexSize, vec2(1.0));
    float cx = vUv.x * size.x - 0.5;
    float i0 = floor(cx);
    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    for (int k = -2; k <= 3; k++) {
        float p = i0 + float(k);
        float w = lanczos3(p - cx);
        vec2 uv = vec2(clamp((p + 0.5) / size.x, 0.0, 1.0), vUv.y);
        acc += texture(uTex, uv).rgb * w;
        wsum += w;
    }
    fragColor = vec4(clamp(acc / max(wsum, 1e-5), 0.0, 1.0), 1.0);
}
"""

# 阶段 2c：可分离 Lanczos3 —— 垂直 6 抽头（输入高 = 源视频高）
_LANCZOS_V_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;

float sinc(float x) {
    if (abs(x) < 1e-5) return 1.0;
    float a = x * 3.141592653589793;
    return sin(a) / a;
}
float lanczos3(float x) {
    if (abs(x) >= 3.0) return 0.0;
    return sinc(x) * sinc(x / 3.0);
}

void main() {
    vec2 size = max(uTexSize, vec2(1.0));
    float cy = vUv.y * size.y - 0.5;
    float i0 = floor(cy);
    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    for (int k = -2; k <= 3; k++) {
        float p = i0 + float(k);
        float w = lanczos3(p - cy);
        vec2 uv = vec2(vUv.x, clamp((p + 0.5) / size.y, 0.0, 1.0));
        acc += texture(uTex, uv).rgb * w;
        wsum += w;
    }
    fragColor = vec4(clamp(acc / max(wsum, 1e-5), 0.0, 1.0), 1.0);
}
"""

# 阶段 3a：效率修复 —— 3×3 轻度 unsharp，结果按 3×3 亮度邻域 min/max 钳制
_RESTORE_FAST_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uStrength;

vec3 tap(vec2 uv) {
    return texture(uTex, clamp(uv, vec2(0.0), vec2(1.0))).rgb;
}

void main() {
    vec2 px = 1.0 / max(uTexSize, vec2(1.0));
    vec3 c = tap(vUv);
    vec3 n = tap(vUv + vec2(0.0, -px.y));
    vec3 s = tap(vUv + vec2(0.0, px.y));
    vec3 e = tap(vUv + vec2(px.x, 0.0));
    vec3 w = tap(vUv + vec2(-px.x, 0.0));
    vec3 avg = (n + s + e + w) * 0.25;
    vec3 sharp = c + (c - avg) * uStrength;
    vec3 lo = min(c, min(min(n, s), min(e, w)));
    vec3 hi = max(c, max(max(n, s), max(e, w)));
    fragColor = vec4(clamp(sharp, lo, hi), 1.0);
}
"""

# 阶段 3b：画质修复 —— 3×3 + 5×5 双尺度 unsharp，边缘自适应增强，防光晕钳制
_RESTORE_QUALITY_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uStrength;

float luma(vec3 c) { return dot(c, vec3(0.299, 0.587, 0.114)); }
vec3 tap(vec2 uv) {
    return texture(uTex, clamp(uv, vec2(0.0), vec2(1.0))).rgb;
}

void main() {
    vec2 px = 1.0 / max(uTexSize, vec2(1.0));
    vec3 c = tap(vUv);
    vec3 n = tap(vUv + vec2(0.0, -px.y));
    vec3 s = tap(vUv + vec2(0.0, px.y));
    vec3 e = tap(vUv + vec2(px.x, 0.0));
    vec3 w = tap(vUv + vec2(-px.x, 0.0));
    vec3 ne = tap(vUv + vec2(px.x, -px.y));
    vec3 nw = tap(vUv + vec2(-px.x, -px.y));
    vec3 se = tap(vUv + vec2(px.x, px.y));
    vec3 sw = tap(vUv + vec2(-px.x, px.y));
    vec3 nn = tap(vUv + vec2(0.0, -2.0 * px.y));
    vec3 ss = tap(vUv + vec2(0.0, 2.0 * px.y));
    vec3 ee = tap(vUv + vec2(2.0 * px.x, 0.0));
    vec3 ww = tap(vUv + vec2(-2.0 * px.x, 0.0));

    // 3×3 高斯近似模糊 + 5×5 宽尺度邻域
    vec3 blur = c * 0.25 + (n + s + e + w) * 0.125 + (ne + nw + se + sw) * 0.0625;
    vec3 wide = (nn + ss + ee + ww) * 0.25;
    float lc = luma(c);
    float grad = abs(luma(n) - luma(s)) + abs(luma(e) - luma(w));
    float edge = clamp(abs(lc - luma(blur)) * 10.0 + grad * 2.0, 0.0, 1.5);
    float amount = uStrength * (0.50 + 0.50 * edge);
    vec3 sharp = c + (c - blur) * amount + (c - wide) * (uStrength * 0.35);

    vec3 lo = min(c, min(min(n, s), min(e, w)));
    lo = min(lo, min(min(nn, ss), min(ee, ww)));
    vec3 hi = max(c, max(max(n, s), max(e, w)));
    hi = max(hi, max(max(nn, ss), max(ee, ww)));
    fragColor = vec4(clamp(sharp, lo, hi), 1.0);
}
"""


# ------------------------------------------------------------------ 补帧着色器

# 直接呈现：uFlip=1 采样顶朝上的原始帧纹理，uFlip=0 采样已经是正向的离屏 FBO
_BLIT_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uFlip;

void main() {
    vec2 uv = vec2(vUv.x, mix(vUv.y, 1.0 - vUv.y, uFlip));
    fragColor = texture(uTex, clamp(uv, vec2(0.0), vec2(1.0)));
}
"""

# 混合补帧：相邻两帧按相位线性混合（输出到正向 FBO）
_BLEND_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTexA;
uniform sampler2D uTexB;
uniform vec2 uTexSize;
uniform float uPhase;

void main() {
    vec2 uv = vec2(vUv.x, 1.0 - vUv.y);
    vec4 a = texture(uTexA, clamp(uv, vec2(0.0), vec2(1.0)));
    vec4 b = texture(uTexB, clamp(uv, vec2(0.0), vec2(1.0)));
    fragColor = mix(a, b, clamp(uPhase, 0.0, 1.0));
}
"""

# 亮度降采样：把原始帧按 uScale×uScale 的块平均成亮度图（3×3 网格采样），
# 输出到正向 FBO（v=0 在画面底部），所以采样原始帧时要翻转 y。
_LUMA_DOWN_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uScale;

void main() {
    vec2 size = max(uTexSize, vec2(1.0));
    vec2 center = vec2(vUv.x * size.x, (1.0 - vUv.y) * size.y);
    float acc = 0.0;
    for (int j = 0; j < 3; j++) {
        for (int i = 0; i < 3; i++) {
            vec2 off = (vec2(float(i), float(j)) - 1.0) * (uScale / 3.0);
            vec2 p = clamp(center + off, vec2(0.5), size - 0.5) / size;
            vec4 c = texture(uTex, p);
            acc += dot(c.rgb, vec3(0.299, 0.587, 0.114));
        }
    }
    fragColor = vec4(vec3(acc / 9.0), 1.0);
}
"""

# 粗层运动估计：1/8 分辨率亮度图上做 ±4 像素（即全分辨率 ±32 像素）的
# 5 点十字块匹配，输出编码后的运动向量（全分辨率像素，范围 ±uFlowRange）。
_FLOW_COARSE_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uLumaA;
uniform sampler2D uLumaB;
uniform vec2 uLumaSize;
uniform float uFlowRange;
uniform float uScale;

float lumaAt(sampler2D t, vec2 uv) {
    return texture(t, clamp(uv, vec2(0.0), vec2(1.0))).r;
}

void main() {
    vec2 px = 1.0 / max(uLumaSize, vec2(1.0));
    float bestCost = 1e9;
    vec2 best = vec2(0.0);
    for (int j = -4; j <= 4; j++) {
        for (int i = -4; i <= 4; i++) {
            vec2 v = vec2(float(i), float(j));
            float cost = 0.0;
            cost += abs(lumaAt(uLumaA, vUv) - lumaAt(uLumaB, vUv + v * px));
            cost += abs(lumaAt(uLumaA, vUv + vec2(px.x, 0.0)) - lumaAt(uLumaB, vUv + (v + vec2(1.0, 0.0)) * px));
            cost += abs(lumaAt(uLumaA, vUv - vec2(px.x, 0.0)) - lumaAt(uLumaB, vUv + (v - vec2(1.0, 0.0)) * px));
            cost += abs(lumaAt(uLumaA, vUv + vec2(0.0, px.y)) - lumaAt(uLumaB, vUv + (v + vec2(0.0, 1.0)) * px));
            cost += abs(lumaAt(uLumaA, vUv - vec2(0.0, px.y)) - lumaAt(uLumaB, vUv + (v - vec2(0.0, 1.0)) * px));
            cost += 0.0015 * dot(v, v);
            if (cost < bestCost) {
                bestCost = cost;
                best = v;
            }
        }
    }
    vec2 flowPx = best * uScale;
    vec2 enc = clamp(flowPx / (2.0 * uFlowRange) + 0.5, 0.0, 1.0);
    fragColor = vec4(enc, 0.0, 1.0);
}
"""

# 细层运动估计：把粗层流场双线性放大到 1/4 分辨率亮度图，再在 ±1 像素内
# 用 3×3 块匹配细化，输出编码后的全分辨率运动向量。
_FLOW_REFINE_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uLumaA;
uniform sampler2D uLumaB;
uniform sampler2D uCoarse;
uniform vec2 uLumaSize;
uniform float uFlowRange;
uniform float uScale;

float lumaAt(sampler2D t, vec2 uv) {
    return texture(t, clamp(uv, vec2(0.0), vec2(1.0))).r;
}
vec2 decodeFlow(vec2 c) {
    return (c - 0.5) * (2.0 * uFlowRange);
}

void main() {
    vec2 px = 1.0 / max(uLumaSize, vec2(1.0));
    vec2 coarsePx = decodeFlow(texture(uCoarse, vUv).rg);
    vec2 base = coarsePx / uScale;
    float bestCost = 1e9;
    vec2 best = base;
    for (int j = -1; j <= 1; j++) {
        for (int i = -1; i <= 1; i++) {
            vec2 cand = base + vec2(float(i), float(j));
            float cost = 0.0;
            for (int by = -1; by <= 1; by++) {
                for (int bx = -1; bx <= 1; bx++) {
                    vec2 o = vec2(float(bx), float(by));
                    cost += abs(lumaAt(uLumaA, vUv + o * px) - lumaAt(uLumaB, vUv + (cand + o) * px));
                }
            }
            cost += 0.0004 * dot(cand, cand);
            if (cost < bestCost) {
                bestCost = cost;
                best = cand;
            }
        }
    }
    vec2 flowPx = best * uScale;
    vec2 enc = clamp(flowPx / (2.0 * uFlowRange) + 0.5, 0.0, 1.0);
    fragColor = vec4(enc, 0.0, 1.0);
}
"""

# 流场打包 + 平滑：RG = 前向流（A→B），BA = 反向流（B→A），3×3 加权平滑并
# 压低与中心差得太远的离群邻居（块边界上的误匹配）。
_FLOW_PACK_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uFwd;
uniform sampler2D uBwd;
uniform vec2 uFlowTexel;
uniform float uFlowRange;

vec2 decodeFlow(vec2 c) {
    return (c - 0.5) * (2.0 * uFlowRange);
}
vec2 encodeFlow(vec2 v) {
    return clamp(v / (2.0 * uFlowRange) + 0.5, 0.0, 1.0);
}

void main() {
    vec2 f0 = decodeFlow(texture(uFwd, vUv).rg);
    vec2 b0 = decodeFlow(texture(uBwd, vUv).rg);
    vec2 fsum = vec2(0.0);
    vec2 bsum = vec2(0.0);
    float wfsum = 0.0;
    float wbsum = 0.0;
    for (int j = -1; j <= 1; j++) {
        for (int i = -1; i <= 1; i++) {
            vec2 o = vec2(float(i), float(j));
            vec2 uv = clamp(vUv + o * uFlowTexel, vec2(0.0), vec2(1.0));
            vec2 f = decodeFlow(texture(uFwd, uv).rg);
            vec2 b = decodeFlow(texture(uBwd, uv).rg);
            float wf = 1.0 / (1.0 + length(f - f0) * 0.25);
            float wb = 1.0 / (1.0 + length(b - b0) * 0.25);
            float wg = (i == 0 && j == 0) ? 1.0 : 0.5;
            fsum += f * (wf * wg);
            bsum += b * (wb * wg);
            wfsum += wf * wg;
            wbsum += wb * wg;
        }
    }
    vec2 fOut = fsum / max(wfsum, 1e-5);
    vec2 bOut = bsum / max(wbsum, 1e-5);
    fragColor = vec4(encodeFlow(fOut), encodeFlow(bOut));
}
"""

# 运动补偿插值：按前向流把 A 往后推 alpha、把 B 往前推 (1-alpha) 后混合；
# 再用该位置的反向流做双向一致性检查，遮挡 / 误匹配区域退回局部线性混合。
_FLOW_INTERP_SHADER = """#version 330 core
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTexA;
uniform sampler2D uTexB;
uniform sampler2D uFlow;
uniform vec2 uTexSize;
uniform float uPhase;
uniform float uFlowRange;

vec2 decodeFlow(vec2 c) {
    return (c - 0.5) * (2.0 * uFlowRange);
}
vec4 sampleRaw(sampler2D t, vec2 uprightUv) {
    vec2 uv = vec2(clamp(uprightUv.x, 0.0, 1.0), 1.0 - clamp(uprightUv.y, 0.0, 1.0));
    return texture(t, uv);
}

void main() {
    vec2 size = max(uTexSize, vec2(1.0));
    float alpha = clamp(uPhase, 0.0, 1.0);
    vec2 uv = vec2(vUv.x, 1.0 - vUv.y);
    vec4 aLin = texture(uTexA, uv);
    vec4 bLin = texture(uTexB, uv);
    vec4 pack = texture(uFlow, vUv);
    vec2 fwd = decodeFlow(pack.rg);
    vec2 posB = vUv + (1.0 - alpha) * fwd / size;
    vec2 bwd = decodeFlow(texture(uFlow, clamp(posB, vec2(0.0), vec2(1.0))).ba);
    float err = length(fwd + bwd);
    float conf = clamp(1.0 - err / 3.0, 0.0, 1.0);
    vec2 posA = vUv - alpha * fwd / size;
    vec4 aWarp = sampleRaw(uTexA, posA);
    vec4 bWarp = sampleRaw(uTexB, posB);
    vec3 warped = mix(aWarp.rgb, bWarp.rgb, alpha);
    vec3 localBlend = mix(aLin.rgb, bLin.rgb, alpha);
    fragColor = vec4(mix(localBlend, warped, conf), 1.0);
}
"""


class SoftwareVideoWidget(QWidget):
    """CPU 回退渲染：没有 OpenGL 时用 Qt 的高质量平滑缩放显示帧（补帧仅做两帧叠加）。"""

    backend_name = "CPU 回退"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._prev_image: QImage | None = None
        self._pair_active = False
        self._phase = 0.0
        self._mode = superres.DEFAULT_MODE
        self._fg_mode = framegen.MODE_OFF
        self.frames_painted = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    @staticmethod
    def _normalize(image: QImage | None) -> QImage | None:
        if image is None or image.isNull():
            return None
        if image.format() != QImage.Format.Format_RGBA8888:
            return image.convertToFormat(QImage.Format.Format_RGBA8888)
        return image

    def set_mode(self, mode: str) -> None:
        self._mode = superres.normalize_mode(mode)
        self.update()

    def set_interp_mode(self, mode: str) -> None:
        self._fg_mode = framegen.normalize_mode(mode)
        if self._fg_mode == framegen.MODE_OFF:
            self._pair_active = False
        self.update()

    def set_frame(self, image: QImage | None) -> None:
        self._pair_active = False
        self._prev_image = None
        self._image = self._normalize(image)
        self.update()

    def set_pair(self, prev_image: QImage | None, cur_image: QImage | None, phase: float = 0.0) -> None:
        prev = self._normalize(prev_image)
        cur = self._normalize(cur_image)
        if prev is None or cur is None:
            self.set_frame(cur)
            return
        self._prev_image = prev
        self._image = cur
        self._phase = max(0.0, min(1.0, float(phase)))
        self._pair_active = True
        self.update()

    def set_phase(self, phase: float) -> None:
        if not self._pair_active:
            return
        value = max(0.0, min(1.0, float(phase)))
        if abs(value - self._phase) > 1e-4:
            self._phase = value
            self.update()

    def clear_pair(self) -> None:
        if self._pair_active:
            self._pair_active = False
            self._prev_image = None
            self.update()

    def clear(self) -> None:
        self._pair_active = False
        self._prev_image = None
        self._image = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            rect = self.rect()
            painter.fillRect(rect, QColor("#000000"))
            if rect.width() <= 0 or rect.height() <= 0:
                return
            dpr = self.devicePixelRatioF() or 1.0
            target_w = max(1, int(round(rect.width() * dpr)))
            target_h = max(1, int(round(rect.height() * dpr)))
            if (
                self._pair_active
                and self._prev_image is not None
                and self._image is not None
                and framegen.is_enabled(self._fg_mode)
            ):
                prev_scaled = self._prev_image.scaled(
                    QSize(target_w, target_h),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawImage(QRectF(rect), prev_scaled)
                if self._phase > 0.001:
                    cur_scaled = self._image.scaled(
                        QSize(target_w, target_h),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    painter.setOpacity(max(0.0, min(1.0, self._phase)))
                    painter.drawImage(QRectF(rect), cur_scaled)
                    painter.setOpacity(1.0)
                self.frames_painted += 1
                return
            image = self._image
            if image is None or image.isNull():
                return
            scaled = image.scaled(
                QSize(target_w, target_h),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawImage(QRectF(rect), scaled)
            self.frames_painted += 1
        finally:
            painter.end()


if QOpenGLWidget is not None:

    class GLVideoWidget(QOpenGLWidget):
        """OpenGL 3.3 多通道着色器渲染控件。"""

        backend_name = "OpenGL 着色器"
        failed = Signal(str)

        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            try:  # 着色器用 GLSL 330，显式请求 OpenGL 3.3 Core；创建失败会退回 CPU
                fmt = QSurfaceFormat()
                fmt.setVersion(3, 3)
                fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
                fmt.setDepthBufferSize(0)
                fmt.setStencilBufferSize(0)
                fmt.setSamples(0)
                self.setFormat(fmt)
            except Exception:  # noqa: BLE001
                pass
            self._mode = superres.DEFAULT_MODE
            self._fg_mode = framegen.MODE_OFF
            self._image: QImage | None = None
            self._dirty = False
            self._gl = None
            self._vao = None
            self._programs: dict[str, object] = {}
            self._tex = None
            self._tex_size = (0, 0)
            # 补帧配对帧（A = prev，B = cur）与插值状态
            self._pair_active = False
            self._pair_prev: QImage | None = None
            self._pair_cur: QImage | None = None
            self._pair_prev_key = 0
            self._pair_cur_key = 0
            self._pair_phase = 0.0
            self._pair_tex_a = None
            self._pair_tex_b = None
            self._pair_size_a = (0, 0)
            self._pair_size_b = (0, 0)
            self._flow_dirty = True
            self._interp_dirty = True
            self._fg_fbo_key: tuple[int, int] | None = None
            self._fbo_luma_a8 = None
            self._fbo_luma_b8 = None
            self._fbo_luma_a4 = None
            self._fbo_luma_b4 = None
            self._fbo_flow_f8 = None
            self._fbo_flow_b8 = None
            self._fbo_flow_f4 = None
            self._fbo_flow_b4 = None
            self._fbo_flow = None
            self._fbo_interp = None
            self.flow_frames = 0
            self.interp_frames = 0
            self._fbo_clamp = None
            self._fbo_h = None
            self._fbo_out = None
            self._fbo_key: tuple[int, int, int, int] | None = None
            self._default_fbo = 0
            self._ready = False
            self._failed = False
            self.frames_uploaded = 0
            self.frames_painted = 0

        # ---- 外部接口 ----
        @staticmethod
        def _normalize_image(image: QImage | None) -> QImage | None:
            if image is None or image.isNull():
                return None
            if image.format() != QImage.Format.Format_RGBA8888:
                return image.convertToFormat(QImage.Format.Format_RGBA8888)
            return image

        def set_mode(self, mode: str) -> None:
            self._mode = superres.normalize_mode(mode)
            self.update()

        def set_interp_mode(self, mode: str) -> None:
            new_mode = framegen.normalize_mode(mode)
            if new_mode == self._fg_mode:
                return
            self._fg_mode = new_mode
            self._flow_dirty = True
            self._interp_dirty = True
            if new_mode == framegen.MODE_OFF:
                self._pair_active = False
            self.update()

        def set_frame(self, image: QImage | None) -> None:
            self._pair_active = False
            self._image = self._normalize_image(image)
            self._dirty = self._image is not None
            self._interp_dirty = True
            self.update()

        def set_pair(
            self, prev_image: QImage | None, cur_image: QImage | None, phase: float = 0.0
        ) -> None:
            """新配对 (A=prev, B=cur)：复用上一对的 B 纹理，只上传新的一帧。"""
            prev_img = self._normalize_image(prev_image)
            cur_img = self._normalize_image(cur_image)
            if prev_img is None or cur_img is None:
                self.set_frame(cur_img)
                return
            prev_key = int(prev_img.cacheKey())
            cur_key = int(cur_img.cacheKey())
            swapped = (
                self._pair_active
                and self._pair_cur_key == prev_key
                and self._pair_tex_a is not None
                and self._pair_tex_b is not None
            )
            if swapped:
                self._pair_tex_a, self._pair_tex_b = self._pair_tex_b, self._pair_tex_a
                self._pair_size_a, self._pair_size_b = self._pair_size_b, self._pair_size_a
                self._pair_tex_b, self._pair_size_b = self._update_frame_texture(
                    self._pair_tex_b, self._pair_size_b, cur_img
                )
            else:
                self._pair_tex_a, self._pair_size_a = self._update_frame_texture(
                    self._pair_tex_a, self._pair_size_a, prev_img
                )
                self._pair_tex_b, self._pair_size_b = self._update_frame_texture(
                    self._pair_tex_b, self._pair_size_b, cur_img
                )
            self._pair_prev = prev_img
            self._pair_cur = cur_img
            self._image = cur_img  # 尺寸变化 / 关闭补帧时可直接回退显示最新帧
            self._pair_prev_key = prev_key
            self._pair_cur_key = cur_key
            self._pair_phase = max(0.0, min(1.0, float(phase)))
            self._pair_active = True
            self._flow_dirty = True
            self._interp_dirty = True
            self.update()

        def set_phase(self, phase: float) -> None:
            if not self._pair_active:
                return
            value = max(0.0, min(1.0, float(phase)))
            if abs(value - self._pair_phase) > 1e-4:
                self._pair_phase = value
                self._interp_dirty = True
                self.update()

        def clear_pair(self) -> None:
            if self._pair_active or self._pair_prev is not None:
                self._pair_active = False
                self._pair_prev = None
                self._pair_cur = None
                self._flow_dirty = True
                self._interp_dirty = True
                self.update()

        def clear(self) -> None:
            self._image = None
            self._dirty = False
            self._pair_active = False
            self._pair_prev = None
            self._pair_cur = None
            self._flow_dirty = True
            self._interp_dirty = True
            self.update()

        # ---- OpenGL 生命周期 ----
        def initializeGL(self) -> None:  # noqa: N802 - Qt 命名
            try:
                context = self.context()
                if context is None or not context.isValid():
                    self._fail("无法创建 OpenGL 上下文")
                    return
                self._gl = context.functions()
                self._vao = QOpenGLVertexArrayObject(self)
                if not self._vao.create():
                    self._fail("无法创建 VAO")
                    return
                sources = {
                    "clamp": _CLAMP_SHADER,
                    "bicubic": _BICUBIC_SHADER,
                    "lanczos_h": _LANCZOS_H_SHADER,
                    "lanczos_v": _LANCZOS_V_SHADER,
                    "restore_fast": _RESTORE_FAST_SHADER,
                    "restore_quality": _RESTORE_QUALITY_SHADER,
                    "blit": _BLIT_SHADER,
                    "blend": _BLEND_SHADER,
                    "luma_down": _LUMA_DOWN_SHADER,
                    "flow_coarse": _FLOW_COARSE_SHADER,
                    "flow_refine": _FLOW_REFINE_SHADER,
                    "flow_pack": _FLOW_PACK_SHADER,
                    "flow_interp": _FLOW_INTERP_SHADER,
                }
                for name, source in sources.items():
                    program = QOpenGLShaderProgram()
                    ok_v = program.addShaderFromSourceCode(
                        QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX_SHADER
                    )
                    ok_f = program.addShaderFromSourceCode(
                        QOpenGLShader.ShaderTypeBit.Fragment, source
                    )
                    if not (ok_v and ok_f and program.link()):
                        self._fail(f"着色器编译失败（{name}）：{program.log().strip()}")
                        return
                    self._programs[name] = program
                self._ready = True
            except Exception as exc:  # noqa: BLE001 - GL 初始化失败时退回 CPU
                self._fail(f"{type(exc).__name__}: {exc}")

        def _fail(self, message: str) -> None:
            if self._failed:
                return
            self._failed = True
            self._ready = False
            # 不在 initializeGL 栈内直接切换控件，延后到事件循环
            QTimer.singleShot(0, lambda: self.failed.emit(message))

        def resizeGL(self, w: int, h: int) -> None:  # noqa: N802 - Qt 命名
            self.update()

        # ---- 资源 ----
        def _new_frame_texture(self, width: int, height: int):
            tex = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
            tex.setFormat(QOpenGLTexture.TextureFormat.RGBA8_UNorm)
            tex.setSize(width, height)
            tex.setMipLevels(1)
            tex.setMinificationFilter(QOpenGLTexture.Filter.Linear)
            tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
            tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            tex.allocateStorage(
                QOpenGLTexture.PixelFormat.RGBA, QOpenGLTexture.PixelType.UInt8
            )
            return tex

        def _update_frame_texture(self, tex, tex_size, image: QImage):
            """把一帧上传进纹理；尺寸变了就重建，尺寸没变就原地覆盖（省分配）。"""
            size = (image.width(), image.height())
            if tex is None or tex_size != size:
                if tex is not None:
                    try:
                        tex.destroy()
                    except Exception:  # noqa: BLE001
                        pass
                tex = self._new_frame_texture(size[0], size[1])
                tex_size = size
            tex.setData(
                QOpenGLTexture.PixelFormat.RGBA,
                QOpenGLTexture.PixelType.UInt8,
                image.constBits(),
            )
            self.frames_uploaded += 1
            return tex, tex_size

        def _ensure_texture(self, image: QImage) -> None:
            self._tex, self._tex_size = self._update_frame_texture(
                self._tex, self._tex_size, image
            )

        def _make_fbo(self, width: int, height: int):
            for internal in (_GL_RGBA16F, _GL_RGBA8):
                fmt = QOpenGLFramebufferObjectFormat()
                fmt.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
                fmt.setInternalTextureFormat(internal)
                fbo = QOpenGLFramebufferObject(max(1, width), max(1, height), fmt)
                if fbo.isValid():
                    return fbo
            return None

        def _ensure_fbos(self, src_w: int, src_h: int, out_w: int, out_h: int) -> bool:
            key = (src_w, src_h, out_w, out_h)
            if self._fbo_key == key and self._fbo_clamp is not None and self._fbo_out is not None:
                return True
            self._fbo_clamp = None
            self._fbo_h = None
            self._fbo_out = None
            clamp = self._make_fbo(src_w, src_h)
            out = self._make_fbo(out_w, out_h)
            if clamp is None or out is None:
                self._fbo_key = None
                return False
            self._fbo_clamp = clamp
            self._fbo_out = out
            self._fbo_h = self._make_fbo(out_w, src_h) if out_w != src_w else clamp
            if self._fbo_h is None:
                self._fbo_key = None
                return False
            self._fbo_key = key
            return True

        def _ensure_fg_fbos(self, src_w: int, src_h: int) -> bool:
            """补帧用的离屏帧缓冲：亮度金字塔、双向流场、插值结果。"""
            key = (src_w, src_h)
            if self._fg_fbo_key == key and self._fbo_interp is not None:
                return True
            self._fbo_luma_a8 = None
            self._fbo_luma_b8 = None
            self._fbo_luma_a4 = None
            self._fbo_luma_b4 = None
            self._fbo_flow_f8 = None
            self._fbo_flow_b8 = None
            self._fbo_flow_f4 = None
            self._fbo_flow_b4 = None
            self._fbo_flow = None
            self._fbo_interp = None
            self._fg_fbo_key = None
            w8 = max(1, (src_w + 7) // 8)
            h8 = max(1, (src_h + 7) // 8)
            w4 = max(1, (src_w + 3) // 4)
            h4 = max(1, (src_h + 3) // 4)
            fbos = {
                "luma_a8": self._make_fbo(w8, h8),
                "luma_b8": self._make_fbo(w8, h8),
                "luma_a4": self._make_fbo(w4, h4),
                "luma_b4": self._make_fbo(w4, h4),
                "flow_f8": self._make_fbo(w8, h8),
                "flow_b8": self._make_fbo(w8, h8),
                "flow_f4": self._make_fbo(w4, h4),
                "flow_b4": self._make_fbo(w4, h4),
                "flow": self._make_fbo(w4, h4),
                "interp": self._make_fbo(src_w, src_h),
            }
            if any(fbo is None for fbo in fbos.values()):
                return False
            self._fbo_luma_a8 = fbos["luma_a8"]
            self._fbo_luma_b8 = fbos["luma_b8"]
            self._fbo_luma_a4 = fbos["luma_a4"]
            self._fbo_luma_b4 = fbos["luma_b4"]
            self._fbo_flow_f8 = fbos["flow_f8"]
            self._fbo_flow_b8 = fbos["flow_b8"]
            self._fbo_flow_f4 = fbos["flow_f4"]
            self._fbo_flow_b4 = fbos["flow_b4"]
            self._fbo_flow = fbos["flow"]
            self._fbo_interp = fbos["interp"]
            self._fg_fbo_key = key
            self._flow_dirty = True
            self._interp_dirty = True
            return True

        def _draw(
            self,
            program,
            tex_id: int,
            fbo,
            view_w: int,
            view_h: int,
            tex_size: tuple[int, int],
            *,
            strength: float | None = None,
            flip: float | None = None,
        ) -> None:
            gl = self._gl
            if fbo is None:
                gl.glBindFramebuffer(_GL_FRAMEBUFFER, int(self._default_fbo))
            else:
                fbo.bind()
            gl.glViewport(0, 0, int(view_w), int(view_h))
            program.bind()
            program_id = program.programId()
            loc = gl.glGetUniformLocation(program_id, "uTex")
            if loc >= 0:
                gl.glUniform1i(loc, 0)
            loc = gl.glGetUniformLocation(program_id, "uTexSize")
            if loc >= 0:
                gl.glUniform2f(loc, float(max(1, tex_size[0])), float(max(1, tex_size[1])))
            if strength is not None:
                loc = gl.glGetUniformLocation(program_id, "uStrength")
                if loc >= 0:
                    gl.glUniform1f(loc, float(strength))
            if flip is not None:
                loc = gl.glGetUniformLocation(program_id, "uFlip")
                if loc >= 0:
                    gl.glUniform1f(loc, float(flip))
            self._vao.bind()
            gl.glActiveTexture(_GL_TEXTURE0)
            gl.glBindTexture(_GL_TEXTURE_2D, int(tex_id))
            gl.glDrawArrays(_GL_TRIANGLES, 0, 3)
            self._vao.release()
            program.release()

        def _draw_multi(
            self,
            program,
            fbo,
            view_w: int,
            view_h: int,
            textures: dict[str, int],
            *,
            vec2: dict[str, tuple[float, float]] | None = None,
            floats: dict[str, float] | None = None,
        ) -> None:
            """多输入通道绘制：按 dict 顺序把纹理绑到纹理单元 0..N。"""
            gl = self._gl
            if fbo is None:
                gl.glBindFramebuffer(_GL_FRAMEBUFFER, int(self._default_fbo))
            else:
                fbo.bind()
            gl.glViewport(0, 0, int(view_w), int(view_h))
            program.bind()
            program_id = program.programId()
            for unit, (name, tex_id) in enumerate(textures.items()):
                loc = gl.glGetUniformLocation(program_id, name)
                if loc >= 0:
                    gl.glUniform1i(loc, unit)
                gl.glActiveTexture(_GL_TEXTURE0 + unit)
                gl.glBindTexture(_GL_TEXTURE_2D, int(tex_id))
            for name, value in (vec2 or {}).items():
                loc = gl.glGetUniformLocation(program_id, name)
                if loc >= 0:
                    gl.glUniform2f(loc, float(value[0]), float(value[1]))
            for name, value in (floats or {}).items():
                loc = gl.glGetUniformLocation(program_id, name)
                if loc >= 0:
                    gl.glUniform1f(loc, float(value))
            self._vao.bind()
            gl.glDrawArrays(_GL_TRIANGLES, 0, 3)
            self._vao.release()
            program.release()

        def _compute_flow(self, src_w: int, src_h: int) -> None:
            """新配对到来时算一次双向运动场（亮度金字塔 → 粗 → 细 → 打包平滑）。"""
            if not (self._pair_tex_a is not None and self._pair_tex_b is not None):
                return
            w8 = self._fbo_luma_a8.width()
            h8 = self._fbo_luma_a8.height()
            w4 = self._fbo_luma_a4.width()
            h4 = self._fbo_luma_a4.height()
            tex_a = self._pair_tex_a.textureId()
            tex_b = self._pair_tex_b.textureId()
            src_size = (float(src_w), float(src_h))
            flow_range = framegen.FLOW_RANGE
            programs = self._programs
            # 1) 亮度金字塔（A/B 各 1/8 与 1/4）
            for fbo, tex_id, scale in (
                (self._fbo_luma_a8, tex_a, 8.0),
                (self._fbo_luma_b8, tex_b, 8.0),
                (self._fbo_luma_a4, tex_a, 4.0),
                (self._fbo_luma_b4, tex_b, 4.0),
            ):
                self._draw_multi(
                    programs["luma_down"], fbo, fbo.width(), fbo.height(),
                    {"uTex": tex_id},
                    vec2={"uTexSize": src_size},
                    floats={"uScale": scale},
                )
            # 2) 粗层双向块匹配
            for fbo, tex_a8, tex_b8 in (
                (self._fbo_flow_f8, self._fbo_luma_a8.texture(), self._fbo_luma_b8.texture()),
                (self._fbo_flow_b8, self._fbo_luma_b8.texture(), self._fbo_luma_a8.texture()),
            ):
                self._draw_multi(
                    programs["flow_coarse"], fbo, w8, h8,
                    {"uLumaA": tex_a8, "uLumaB": tex_b8},
                    vec2={"uLumaSize": (float(w8), float(h8))},
                    floats={"uFlowRange": flow_range, "uScale": 8.0},
                )
            # 3) 细层双向块匹配
            for fbo, coarse, tex_a4, tex_b4 in (
                (self._fbo_flow_f4, self._fbo_flow_f8.texture(),
                 self._fbo_luma_a4.texture(), self._fbo_luma_b4.texture()),
                (self._fbo_flow_b4, self._fbo_flow_b8.texture(),
                 self._fbo_luma_b4.texture(), self._fbo_luma_a4.texture()),
            ):
                self._draw_multi(
                    programs["flow_refine"], fbo, w4, h4,
                    {"uLumaA": tex_a4, "uLumaB": tex_b4, "uCoarse": coarse},
                    vec2={"uLumaSize": (float(w4), float(h4))},
                    floats={"uFlowRange": flow_range, "uScale": 4.0},
                )
            # 4) 打包 + 离群抑制平滑
            self._draw_multi(
                programs["flow_pack"], self._fbo_flow, w4, h4,
                {"uFwd": self._fbo_flow_f4.texture(), "uBwd": self._fbo_flow_b4.texture()},
                vec2={"uFlowTexel": (1.0 / w4, 1.0 / h4)},
                floats={"uFlowRange": flow_range},
            )
            self.flow_frames += 1
            self._flow_dirty = False
            self._interp_dirty = True

        def _render_interp(self, src_w: int, src_h: int) -> None:
            """按当前相位把 A/B 合成为一帧（相位推进时只重跑这一趟）。"""
            tex_a = self._pair_tex_a.textureId()
            tex_b = self._pair_tex_b.textureId()
            size = (float(src_w), float(src_h))
            phase = self._pair_phase
            if self._fg_mode == framegen.MODE_FLOW:
                self._draw_multi(
                    self._programs["flow_interp"], self._fbo_interp, src_w, src_h,
                    {"uTexA": tex_a, "uTexB": tex_b, "uFlow": self._fbo_flow.texture()},
                    vec2={"uTexSize": size},
                    floats={"uPhase": phase, "uFlowRange": framegen.FLOW_RANGE},
                )
            else:
                self._draw_multi(
                    self._programs["blend"], self._fbo_interp, src_w, src_h,
                    {"uTexA": tex_a, "uTexB": tex_b},
                    vec2={"uTexSize": size},
                    floats={"uPhase": phase},
                )
            self.interp_frames += 1
            self._interp_dirty = False

        # ---- 绘制 ----
        def paintGL(self) -> None:  # noqa: N802 - Qt 命名
            if self._failed:
                return
            try:
                self._default_fbo = int(self.defaultFramebufferObject())
                gl = self._gl
                if gl is None:
                    return
                dpr = self.devicePixelRatioF() or 1.0
                out_w = max(1, int(round(self.width() * dpr)))
                out_h = max(1, int(round(self.height() * dpr)))
                image = self._image
                fg_on = framegen.is_enabled(self._fg_mode)
                use_pair = (
                    fg_on
                    and self._pair_active
                    and self._pair_tex_a is not None
                    and self._pair_tex_b is not None
                    and self._pair_size_a == self._pair_size_b
                )
                if use_pair:
                    src_w, src_h = self._pair_size_b
                elif image is not None and not image.isNull():
                    src_w, src_h = image.width(), image.height()
                else:
                    src_w, src_h = 0, 0
                if not self._ready or src_w <= 0 or src_h <= 0:
                    gl.glBindFramebuffer(_GL_FRAMEBUFFER, self._default_fbo)
                    gl.glViewport(0, 0, out_w, out_h)
                    gl.glClearColor(0.0, 0.0, 0.0, 1.0)
                    gl.glClear(_GL_COLOR_BUFFER_BIT)
                    return
                mode = superres.normalize_mode(self._mode)
                # 补帧：源分辨率合成一帧（正向 FBO），可继续叠加超分链
                if use_pair:
                    if not self._ensure_fg_fbos(src_w, src_h):
                        self._fail("无法创建补帧用离屏帧缓冲")
                        return
                    if self._flow_dirty:
                        self._compute_flow(src_w, src_h)
                    if self._interp_dirty:
                        self._render_interp(src_w, src_h)
                    current = self._fbo_interp.texture()
                    source_is_raw = False
                else:
                    self._ensure_texture(image)
                    self._dirty = False
                    current = self._tex.textureId()
                    source_is_raw = True
                flip = 1.0 if source_is_raw else 0.0
                if mode == superres.MODE_OFF:
                    self._draw(
                        self._programs["blit"], current, None,
                        out_w, out_h, (src_w, src_h), flip=flip,
                    )
                    self.frames_painted += 1
                    return
                if not self._ensure_fbos(src_w, src_h, out_w, out_h):
                    self._fail("无法创建离屏帧缓冲")
                    return

                upscale = superres.should_upscale(src_w, src_h, out_w, out_h)
                # 1) 高光钳制（去光环）
                self._draw(
                    self._programs["clamp"],
                    current,
                    self._fbo_clamp,
                    src_w,
                    src_h,
                    (src_w, src_h),
                    flip=flip,
                )
                current = self._fbo_clamp.texture()
                # 2) 超采样放大 / 高质量重采样
                if upscale and mode == superres.MODE_QUALITY:
                    self._draw(
                        self._programs["lanczos_h"],
                        current,
                        self._fbo_h,
                        out_w,
                        src_h,
                        (src_w, src_h),
                    )
                    current = self._fbo_h.texture()
                    self._draw(
                        self._programs["lanczos_v"],
                        current,
                        self._fbo_out,
                        out_w,
                        out_h,
                        (out_w, src_h),
                    )
                    current = self._fbo_out.texture()
                else:
                    self._draw(
                        self._programs["bicubic"],
                        current,
                        self._fbo_out,
                        out_w,
                        out_h,
                        (src_w, src_h),
                    )
                    current = self._fbo_out.texture()
                # 3) 边缘自适应修复锐化 → 写回屏幕
                restore_key = (
                    "restore_quality"
                    if mode == superres.MODE_QUALITY
                    else "restore_fast"
                )
                self._draw(
                    self._programs[restore_key],
                    current,
                    None,
                    out_w,
                    out_h,
                    (out_w, out_h),
                    strength=superres.RESTORE_STRENGTH.get(mode, 0.0),
                )
                self.frames_painted += 1
            except Exception as exc:  # noqa: BLE001 - 运行期 GL 异常退回 CPU
                self._fail(f"{type(exc).__name__}: {exc}")

else:
    GLVideoWidget = None  # type: ignore[assignment,misc]


class SuperResolutionSurface(QWidget):
    """超分辨率输出容器：放在视频画布上、字幕与 HUD 下方。

    优先 OpenGL 着色器；在离屏环境 / 创建失败 / 着色器编译失败时无缝退回 CPU 缩放，
    并发出 ``backend_changed`` 供上层写终端日志。
    """

    backend_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._mode = superres.DEFAULT_MODE
        self._fg_mode = framegen.DEFAULT_MODE
        self._image: QImage | None = None
        self._pair_prev: QImage | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._gl_widget = None
        self._software = SoftwareVideoWidget(self)
        self._software.hide()
        backend = os.environ.get("MINXI_SR_RENDERER", "").strip().lower()
        platform = ""
        try:
            platform = QApplication.platformName().lower()
        except Exception:  # noqa: BLE001
            platform = ""
        allow_gl = (
            GLVideoWidget is not None
            and not _GL_IMPORT_ERROR
            and backend != "software"
            and platform not in ("offscreen", "minimal", "vnc")
        )
        if allow_gl:
            try:
                self._gl_widget = GLVideoWidget(self)
                self._gl_widget.set_mode(self._mode)
                self._gl_widget.set_interp_mode(self._fg_mode)
                self._gl_widget.failed.connect(self._on_gl_failed)
                self._layout.addWidget(self._gl_widget)
            except Exception:  # noqa: BLE001
                self._gl_widget = None
        if self._gl_widget is None:
            self._layout.addWidget(self._software)
            self._software.show()
        self._fallback_timer = QTimer(self)
        self._fallback_timer.setSingleShot(True)
        self._fallback_timer.setInterval(1200)
        self._fallback_timer.timeout.connect(self._check_gl_ready)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#000000"))
        finally:
            painter.end()

    # ---- 操作 ----
    def set_mode(self, mode: str) -> None:
        self._mode = superres.normalize_mode(mode)
        if self._gl_widget is not None:
            self._gl_widget.set_mode(self._mode)
        self._software.set_mode(self._mode)
        self.update()

    def activate_backend(self) -> None:
        """显示时确保当前后端控件可见（用于外部直接 show() 容器的场景）。"""
        if self._gl_widget is not None and not self._gl_widget.isVisible():
            self._gl_widget.show()
        elif self._gl_widget is None and not self._software.isVisible():
            self._software.show()

    def set_frame(self, image: QImage | None) -> None:
        self._image = image
        self._pair_prev = None
        # 两个后端都保存最新帧：当前可见的立即绘制，隐藏的留待切换 / 显示时用
        if self._gl_widget is not None:
            self._gl_widget.set_frame(image)
        self._software.set_frame(image)

    # ---- 补帧 ----
    def set_interp_mode(self, mode: str) -> None:
        self._fg_mode = framegen.normalize_mode(mode)
        if self._gl_widget is not None:
            self._gl_widget.set_interp_mode(self._fg_mode)
        self._software.set_interp_mode(self._fg_mode)

    def set_pair(
        self, prev_image: QImage | None, cur_image: QImage | None, phase: float = 0.0
    ) -> None:
        """新配对 (A=prev, B=cur)：两个后端都保存，隐藏后端留待切换时用。"""
        self._pair_prev = prev_image
        self._image = cur_image
        if self._gl_widget is not None:
            self._gl_widget.set_pair(prev_image, cur_image, phase)
        self._software.set_pair(prev_image, cur_image, phase)

    def set_phase(self, phase: float) -> None:
        if self._gl_widget is not None:
            self._gl_widget.set_phase(phase)
        self._software.set_phase(phase)

    def clear_pair(self) -> None:
        self._pair_prev = None
        if self._gl_widget is not None:
            self._gl_widget.clear_pair()
        self._software.clear_pair()

    def interp_frames(self) -> int:
        if self._gl_widget is not None:
            return int(self._gl_widget.interp_frames)
        return 0

    def flow_frames(self) -> int:
        if self._gl_widget is not None:
            return int(self._gl_widget.flow_frames)
        return 0

    def clear(self) -> None:
        self._image = None
        self._pair_prev = None
        if self._gl_widget is not None:
            self._gl_widget.clear()
        self._software.clear()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self.activate_backend()
        if self._gl_widget is not None:
            self._fallback_timer.start()

    # ---- 后端切换 ----
    def _on_gl_failed(self, message: str) -> None:
        if self._gl_widget is not None:
            self._gl_widget.hide()
            self._gl_widget.deleteLater()
            self._gl_widget = None
        self._fallback_timer.stop()
        self._layout.addWidget(self._software)
        self._software.set_mode(self._mode)
        self._software.set_interp_mode(self._fg_mode)
        if self._image is not None:
            if self._pair_prev is not None:
                self._software.set_pair(self._pair_prev, self._image)
            else:
                self._software.set_frame(self._image)
        self._software.show()
        self.backend_changed.emit(f"超分辨率着色器不可用（{message}），已退回 CPU 高质量缩放")

    def _check_gl_ready(self) -> None:
        if self._gl_widget is None:
            return
        if not getattr(self._gl_widget, "_ready", False):
            self._on_gl_failed("OpenGL 渲染未就绪")

    def backend_name(self) -> str:
        if self._gl_widget is not None:
            return self._gl_widget.backend_name
        return self._software.backend_name

    def is_gl_backend(self) -> bool:
        return self._gl_widget is not None

    def frames_painted(self) -> int:
        if self._gl_widget is not None:
            return int(self._gl_widget.frames_painted)
        return int(self._software.frames_painted)
