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
"""

from __future__ import annotations

import os

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QSurfaceFormat
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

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


class SoftwareVideoWidget(QWidget):
    """CPU 回退渲染：没有 OpenGL 时用 Qt 的高质量平滑缩放显示帧。"""

    backend_name = "CPU 回退"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._mode = superres.DEFAULT_MODE
        self.frames_painted = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_mode(self, mode: str) -> None:
        self._mode = superres.normalize_mode(mode)
        self.update()

    def set_frame(self, image: QImage | None) -> None:
        if image is None or image.isNull():
            self._image = None
        elif image.format() != QImage.Format.Format_RGBA8888:
            self._image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        else:
            self._image = image
        self.update()

    def clear(self) -> None:
        self._image = None
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            rect = self.rect()
            painter.fillRect(rect, QColor("#000000"))
            image = self._image
            if image is None or image.isNull() or rect.width() <= 0 or rect.height() <= 0:
                return
            dpr = self.devicePixelRatioF() or 1.0
            target_w = max(1, int(round(rect.width() * dpr)))
            target_h = max(1, int(round(rect.height() * dpr)))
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
            self._image: QImage | None = None
            self._dirty = False
            self._gl = None
            self._vao = None
            self._programs: dict[str, object] = {}
            self._tex = None
            self._tex_size = (0, 0)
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
        def set_mode(self, mode: str) -> None:
            self._mode = superres.normalize_mode(mode)
            self.update()

        def set_frame(self, image: QImage | None) -> None:
            if image is None or image.isNull():
                self._image = None
            elif image.format() != QImage.Format.Format_RGBA8888:
                self._image = image.convertToFormat(QImage.Format.Format_RGBA8888)
            else:
                self._image = image
            self._dirty = self._image is not None
            self.update()

        def clear(self) -> None:
            self._image = None
            self._dirty = False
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
        def _ensure_texture(self, image: QImage) -> None:
            size = (image.width(), image.height())
            if self._tex is None or self._tex_size != size:
                if self._tex is not None:
                    try:
                        self._tex.destroy()
                    except Exception:  # noqa: BLE001
                        pass
                tex = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
                tex.setFormat(QOpenGLTexture.TextureFormat.RGBA8_UNorm)
                tex.setSize(size[0], size[1])
                tex.setMipLevels(1)
                tex.setMinificationFilter(QOpenGLTexture.Filter.Linear)
                tex.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                tex.allocateStorage(
                    QOpenGLTexture.PixelFormat.RGBA, QOpenGLTexture.PixelType.UInt8
                )
                self._tex = tex
                self._tex_size = size
            self._tex.setData(
                QOpenGLTexture.PixelFormat.RGBA,
                QOpenGLTexture.PixelType.UInt8,
                image.constBits(),
            )
            self.frames_uploaded += 1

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
                mode = superres.normalize_mode(self._mode)
                if not self._ready or mode == superres.MODE_OFF or image is None or image.isNull():
                    gl.glBindFramebuffer(_GL_FRAMEBUFFER, self._default_fbo)
                    gl.glViewport(0, 0, out_w, out_h)
                    gl.glClearColor(0.0, 0.0, 0.0, 1.0)
                    gl.glClear(_GL_COLOR_BUFFER_BIT)
                    return
                src_w, src_h = image.width(), image.height()
                if src_w <= 0 or src_h <= 0:
                    return
                self._ensure_texture(image)
                self._dirty = False
                if not self._ensure_fbos(src_w, src_h, out_w, out_h):
                    self._fail("无法创建离屏帧缓冲")
                    return

                upscale = superres.should_upscale(src_w, src_h, out_w, out_h)
                # 1) 高光钳制（去光环）
                self._draw(
                    self._programs["clamp"],
                    self._tex.textureId(),
                    self._fbo_clamp,
                    src_w,
                    src_h,
                    (src_w, src_h),
                    flip=1.0,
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
        self._image: QImage | None = None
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
        # 两个后端都保存最新帧：当前可见的立即绘制，隐藏的留待切换 / 显示时用
        if self._gl_widget is not None:
            self._gl_widget.set_frame(image)
        self._software.set_frame(image)

    def clear(self) -> None:
        self._image = None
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
        if self._image is not None:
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
