"""Widgets/windows that display engine textures.

TextureBlitter holds the per-context GL objects (VAOs are not shared between
contexts) and draws a texture letterboxed into the current framebuffer.
"""

from __future__ import annotations

import time

from typing import Callable, Optional

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QOpenGLContext, QPainter, QSurfaceFormat, QKeyEvent
from PySide6.QtOpenGL import QOpenGLWindow
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QWidget

from lumina.render import shaders
from lumina.render.gl import GL, Program

TextureProvider = Callable[[], Optional[tuple]]


def letterbox(tex_w: int, tex_h: int, area_w: float, area_h: float) -> QRectF:
    if tex_w <= 0 or tex_h <= 0 or area_w <= 0 or area_h <= 0:
        return QRectF(0, 0, area_w, area_h)
    k = min(area_w / tex_w, area_h / tex_h)
    w, h = tex_w * k, tex_h * k
    return QRectF((area_w - w) / 2, (area_h - h) / 2, w, h)


class TextureBlitter:
    def __init__(self):
        self.program = Program(shaders.QUAD_VS, shaders.DISPLAY_FS)
        self.vao = int(GL.glGenVertexArrays(1))

    def draw(self, tex_id: int, x: int, y: int, w: int, h: int) -> None:
        GL.glViewport(int(x), int(y), int(w), int(h))
        self.program.use()
        self.program.set_int("u_flip", 1)
        self.program.set_int("u_tex", 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex_id)
        GL.glBindVertexArray(self.vao)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        GL.glBindVertexArray(0)
        GL.glUseProgram(0)

    def delete(self) -> None:
        self.program.delete()
        GL.glDeleteVertexArrays(1, [self.vao])


def _paint_texture(blitter: TextureBlitter, engine, provider: TextureProvider, width_px: int, height_px: int,
                   bg: QColor, margin_px: int = 0) -> Optional[QRectF]:
    GL.glDisable(GL.GL_BLEND)
    GL.glDisable(GL.GL_STENCIL_TEST)
    GL.glDisable(GL.GL_DEPTH_TEST)
    GL.glViewport(0, 0, width_px, height_px)
    GL.glClearColor(bg.redF(), bg.greenF(), bg.blueF(), 1.0)
    GL.glClear(GL.GL_COLOR_BUFFER_BIT)
    tex = provider() if provider else None
    if not tex:
        return None
    tex_id, tw, th = tex
    engine.wait_gpu()
    rect = letterbox(tw, th, width_px - 2 * margin_px, height_px - 2 * margin_px).translated(margin_px, margin_px)
    # GL viewport origin is bottom-left
    blitter.draw(tex_id, round(rect.x()), round(height_px - rect.y() - rect.height()),
                 round(rect.width()), round(rect.height()))
    return rect


class _Overlay(QWidget):
    """Transparent raster layer above a TextureView.

    Painting with QPainter directly on a QOpenGLWidget uses the GL paint engine,
    whose state queries stall until the GPU has finished all queued work
    (~15 ms per view here). A plain child widget is composited by Qt instead.
    """

    def __init__(self, view: "TextureView"):
        super().__init__(view)
        self.view = view
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setStyleSheet("background: transparent;")

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        view = self.view
        if view.placeholder and not (view.provider and view.provider()):
            painter.setPen(QColor("#5b616b"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, view.placeholder)
        view.paint_overlay(painter)
        painter.end()


class TextureView(QOpenGLWidget):
    """Shows an engine texture, letterboxed. Subclasses draw overlays in paint_overlay().

    In-app views repaint at most `max_hz` times per second (set from the performance settings), the
    projector OutputWindow shows every rendered frame."""

    max_hz: float = 30.0

    def __init__(self, engine, provider: TextureProvider | None = None, parent=None,
                 background: QColor = QColor("#0d0e10")):
        super().__init__(parent)
        self.engine = engine
        self.provider = provider
        self.background = background
        self._blitter: TextureBlitter | None = None
        self._content = QRectF()
        self.placeholder = ""
        self.margin = 0  # logical px around the texture
        self.setMinimumSize(80, 60)
        self.overlay = _Overlay(self)
        self._last_paint = 0.0
        engine.frame_rendered.connect(self._on_frame)

    def set_provider(self, provider: TextureProvider | None) -> None:
        self.provider = provider
        self.update()
        self.overlay.update()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.overlay.setGeometry(self.rect())

    def _on_frame(self) -> None:
        if not self.isVisible():
            return
        now = time.perf_counter()
        if now - self._last_paint >= 1.0 / max(TextureView.max_hz, 1.0) - 0.004:
            self._last_paint = now
            self.update()

    def content_rect(self) -> QRectF:
        """Area (logical widget coordinates) where the texture is displayed."""
        return QRectF(self._content)

    def initializeGL(self) -> None:
        self._blitter = TextureBlitter()
        ctx = self.context()
        ctx.aboutToBeDestroyed.connect(self._cleanup)

    def _cleanup(self) -> None:
        if self._blitter is not None:
            self.makeCurrent()
            self._blitter.delete()
            self._blitter = None
            self.doneCurrent()

    def paintGL(self) -> None:
        if self._blitter is None:
            return
        dpr = self.devicePixelRatioF()
        w, h = int(self.width() * dpr), int(self.height() * dpr)
        rect = _paint_texture(self._blitter, self.engine, self.provider, w, h, self.background,
                              int(self.margin * dpr))
        content = QRectF(rect.x() / dpr, rect.y() / dpr, rect.width() / dpr, rect.height() / dpr) \
            if rect is not None else QRectF()
        if (content.isNull()) != (self._content.isNull()):
            self.overlay.update()  # placeholder visibility changed
        self._content = content

    def paint_overlay(self, painter: QPainter) -> None:
        """Override to draw on top of the texture (raster painter, logical coordinates)."""


class OutputWindow(QOpenGLWindow):
    """Top-level projector window. Uses its own vsync'ed swap chain."""

    close_requested = Signal()
    fullscreen_toggle_requested = Signal()

    def __init__(self, engine, provider: TextureProvider):
        share = QOpenGLContext.globalShareContext()
        super().__init__(share, QOpenGLWindow.UpdateBehavior.NoPartialUpdate)
        fmt = QSurfaceFormat.defaultFormat()
        fmt.setSwapInterval(1)
        self.setFormat(fmt)
        self.engine = engine
        self.provider = provider
        self._blitter: TextureBlitter | None = None
        self.setTitle("Lumina Output")
        engine.frame_rendered.connect(self._on_frame)

    def _on_frame(self) -> None:
        if self.isVisible():
            self.update()

    def initializeGL(self) -> None:
        self._blitter = TextureBlitter()

    def paintGL(self) -> None:
        if self._blitter is None:
            return
        dpr = self.devicePixelRatio()
        _paint_texture(self._blitter, self.engine, self.provider, int(self.width() * dpr),
                       int(self.height() * dpr), QColor(0, 0, 0))

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close_requested.emit()
        elif event.key() in (Qt.Key.Key_F, Qt.Key.Key_F11):
            self.fullscreen_toggle_requested.emit()
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.fullscreen_toggle_requested.emit()

    def closeEvent(self, event) -> None:
        self.close_requested.emit()
        super().closeEvent(event)

    def release(self) -> None:
        if self._blitter is not None and self.context() is not None:
            self.makeCurrent()
            self._blitter.delete()
            self._blitter = None
            self.doneCurrent()
