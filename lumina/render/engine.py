"""RenderEngine: GPU pipeline for clips, layers, composition, mapping output and frame taps.

Pipeline per tick (all on the GPU, one shared OpenGL context):

    for each clip that is live (active / transition / crossfader / preview):
        upload new frame planes (shared per live input)  ->  convert (YUV/NV12 -> RGB)
        ->  effect chain (ping-pong; feedback & history state per clip)
    for each layer:  layer canvas (composition sized, transparent)
        = clip A [+ clip B] with transform, clip opacity and transition / crossfader mix
    composition = blend(layer canvases bottom->top, layer opacity, blend mode)
                  -> composition effects (master chain + mix effects of active clips)
                  -> flash guard (max. N flashes per second, see render/flash_guard.py)
    output      = mapping surfaces (stencil-masked polygons, per-pixel homography)
                  or the composition fitted to the output when mapping is off
                  -> flash guard
    taps        = asynchronous PBO readbacks for recording / NDI

Parameter values come from the models, passed through the ModulationEngine
(BPM, audio, MIDI, OSC). Views (preview, composition, mapping editor, projector
window) live in their own contexts that share textures with the engine
context, so they only draw the finished textures.
"""

from __future__ import annotations

import ctypes
import logging
import os
import random
import time

import numpy as np
from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QOffscreenSurface, QOpenGLContext

from lumina.ai.matting import MATTING
from lumina.core.performance import REFERENCE_FPS
from lumina.clips.transform import TRANSFORM_SPECS, inverse_uv_matrix
from lumina.core.enums import blend_index, fit_scale
from lumina.core.params import FILE, FloatParam
from lumina.effects.base import EffectDefinition
from lumina.mapping.geometry import quad_pixel_size
from lumina.mapping.surface import COMPOSITION
from lumina.playback.frames import BGRA, BGRX, GRAY, NV12, RGBX, YUV420, FrameData
from lumina.playback.manager import PlaybackManager
from lumina.render import shaders
from lumina.render.gl import GL, Framebuffer, PingPong, Program, ShaderError, Texture, ensure_pingpong
from lumina.render.flash_guard import FlashGuard
from lumina.render.resources import get_loader
from lumina.session import Session

log = logging.getLogger(__name__)

MAX_LAYER_DIM = 2048
PREWARM_DELAY_S = 3.0          # start compiling unused effect shaders this long after start-up
PREWARM_MIN_SPARE_S = 0.008    # ... only in frames that leave this much (and half) of their budget
SURFACE_COLORS = [(0.13, 0.72, 0.81), (0.95, 0.55, 0.15), (0.55, 0.85, 0.3), (0.85, 0.3, 0.6),
                  (0.95, 0.85, 0.2), (0.45, 0.45, 0.95), (0.9, 0.3, 0.3), (0.3, 0.9, 0.75)]
_OPACITY = FloatParam("opacity", "Opacity", 1.0)
_XFADE = FloatParam("crossfader", "Crossfader", 0.0)
_TRANSITION_MODE = {"Crossfade": 0, "Fade to Black": 1, "Fade to White": 1, "Dissolve": 2}
_IDENTITY = np.eye(3)
MATTE_UNIT = 7                 # texture unit of u_matte (1 = feedback, 2.. = history, 8.. = file parameters)
MATTE_REF_S = 1 / 15          # mask smoothing is specified per 1/15 s


def _blit(src: Framebuffer, dst: Framebuffer) -> None:
    GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, src.id)
    GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, dst.id)
    GL.glBlitFramebuffer(0, 0, src.width, src.height, 0, 0, dst.width, dst.height,
                         GL.GL_COLOR_BUFFER_BIT, GL.GL_LINEAR if (src.width, src.height) != (dst.width, dst.height)
                         else GL.GL_NEAREST)


# memmove that keeps the GIL: ctypes.memmove (CFUNCTYPE) releases the GIL and must re-acquire it
# afterwards, which waits up to sys.getswitchinterval() (5 ms) while decoder threads run Python code.
# Copying ~17 MB of frame planes into mapped PBOs takes < 1 ms, so holding the GIL is far cheaper.
_memmove_gil = ctypes.PYFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)(
    ctypes._memmove_addr)


def _copy_jobs(jobs: list) -> None:
    """Run memmove jobs [(dst, src, nbytes)] without releasing the GIL."""
    for dst, src, n in jobs:
        _memmove_gil(dst, src, n)


class _Planes:
    """Uploaded frame planes. Shared by all clips of one live input (camera, NDI).

    Uploads go through a pixel buffer object: the planes are copied into a
    freshly invalidated PBO and glTexSubImage2D reads from it asynchronously.
    A direct glTexSubImage2D from client memory stalls the render thread
    (~0.85 ms per 1080p plane on an Intel iGPU, 18 ms/frame with 8 videos).
    """

    USE_PBO = os.environ.get("LUMINA_NO_PBO", "") in ("", "0")    # LUMINA_NO_PBO=1: direct uploads
    PBO_RING = 3          # a buffer is rewritten 3 uploads later; the GPU is at most ~2 frames behind

    def __init__(self):
        self.textures: list[Texture] = []
        self.fmt: str | None = None
        self.size = (0, 0)
        self.serial = -1
        self.meta: FrameData | None = None
        self.used = 0.0
        self._pbos: list[int] = []
        self._pbo_size = 0
        self._pbo_index = 0
        self._pending = None
        self._aux: "_Planes | None" = None     # outgoing frame of a cross-fade (FrameData.mix_from)
        self.mask: "_Planes | None" = None     # person mask that belongs to this frame (ai/matting.py)

    def aux(self) -> "_Planes":
        if self._aux is None:
            self._aux = _Planes()
        return self._aux

    def _ensure_pbos(self, size: int) -> None:
        if self._pbos and self._pbo_size >= size:
            return
        if self._pbos:
            GL.glDeleteBuffers(len(self._pbos), self._pbos)
        self._pbos = [int(b) for b in np.atleast_1d(GL.glGenBuffers(self.PBO_RING))]
        for b in self._pbos:
            GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, b)
            GL.glBufferData(GL.GL_PIXEL_UNPACK_BUFFER, size, None, GL.GL_STREAM_DRAW)
        GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
        self._pbo_size = size

    def upload(self, frame: FrameData) -> None:
        if frame.serial == self.serial:
            return
        self._staged_upload(frame)

    def _prepare_textures(self, frame: FrameData) -> None:
        if self.fmt != frame.fmt or self.size != (frame.width, frame.height):
            # only this frame's textures: the cross-fade planes (aux) manage their own size
            for t in self.textures:
                t.delete()
            self.textures = []
            w, h = frame.width, frame.height
            cw, ch = (w + 1) // 2, (h + 1) // 2
            if frame.fmt == YUV420:
                self.textures = [Texture(w, h, GL.GL_R8, GL.GL_RED), Texture(cw, ch, GL.GL_R8, GL.GL_RED),
                                 Texture(cw, ch, GL.GL_R8, GL.GL_RED)]
            elif frame.fmt == GRAY:
                self.textures = [Texture(w, h, GL.GL_R8, GL.GL_RED)]
            elif frame.fmt == NV12:
                self.textures = [Texture(w, h, GL.GL_R8, GL.GL_RED), Texture(cw, ch, GL.GL_RG8, GL.GL_RG)]
            elif frame.fmt in (BGRA, BGRX):
                self.textures = [Texture(w, h, GL.GL_RGBA8, GL.GL_BGRA)]
            else:
                self.textures = [Texture(w, h)]
            self.fmt, self.size = frame.fmt, (w, h)

    def begin_upload(self, frame: FrameData):
        """Map a PBO for `frame` and return the copy jobs [(dst, src, nbytes)] (run them with _copy_jobs,
        then call finish_upload). None if nothing to do or PBOs are unavailable."""
        if frame.serial == self.serial or self._pending is not None or not self.USE_PBO:
            return None
        self._prepare_textures(frame)
        planes = [np.ascontiguousarray(p) for p in frame.planes]
        offsets, total = [], 0
        for p in planes:
            offsets.append(total)
            total += (p.nbytes + 255) & ~255
        try:
            self._ensure_pbos(total)
            pbo = self._pbos[self._pbo_index]
            self._pbo_index = (self._pbo_index + 1) % len(self._pbos)
            GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, pbo)
            # Unsynchronized mapping of a ring buffer: no driver stall and no fresh allocation
            # (orphaning with INVALIDATE costs page faults on every upload: ~2 GB/s vs ~6+ GB/s).
            ptr = GL.glMapBufferRange(GL.GL_PIXEL_UNPACK_BUFFER, 0, total,
                                      GL.GL_MAP_WRITE_BIT | GL.GL_MAP_UNSYNCHRONIZED_BIT)
        except Exception:  # noqa: BLE001
            log.debug("PBO map failed", exc_info=True)
            ptr = None
        finally:
            GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
        if not ptr:
            return None
        base = ptr if isinstance(ptr, int) else ctypes.cast(ptr, ctypes.c_void_p).value
        self._pending = (frame, planes, offsets, pbo)
        return [(base + off, p.ctypes.data, p.nbytes) for p, off in zip(planes, offsets)]

    def finish_upload(self) -> None:
        if self._pending is None:
            return
        frame, planes, offsets, pbo = self._pending
        self._pending = None
        GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, pbo)
        try:
            GL.glUnmapBuffer(GL.GL_PIXEL_UNPACK_BUFFER)
            for tex, off, row in zip(self.textures, offsets, frame.row_lengths):
                tex.upload_from_pbo(off, row if row != tex.width else 0)
        finally:
            GL.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
        self.serial = frame.serial
        self.meta = frame

    def _staged_upload(self, frame: FrameData) -> None:
        jobs = self.begin_upload(frame)
        if jobs is None:
            if frame.serial != self.serial and self._pending is None:      # no PBO: direct upload
                self._prepare_textures(frame)
                for tex, data, row in zip(self.textures, frame.planes, frame.row_lengths):
                    tex.upload(np.ascontiguousarray(data), row if row != tex.width else 0)
                self.serial = frame.serial
                self.meta = frame
            return
        _copy_jobs(jobs)
        self.finish_upload()

    def delete(self) -> None:
        if self._pending is not None:
            self.finish_upload()
        for t in self.textures:
            t.delete()
        self.textures = []
        if self._pbos:
            GL.glDeleteBuffers(len(self._pbos), self._pbos)
            self._pbos, self._pbo_size = [], 0
        self.serial = -1
        self.fmt = None
        if self._aux is not None:
            self._aux.delete()
            self._aux = None
        if self.mask is not None:
            self.mask.delete()
            self.mask = None


class _FxState:
    """Per (clip, effect) GPU state for feedback / history effects."""

    def __init__(self):
        self.feedback: Framebuffer | None = None
        self.ring: list[Framebuffer] = []
        self.pos = -1
        self.count = 0
        self.matte: list[Framebuffer] = []       # smoothed person mask: [current, previous]
        self.matte_serial = -1
        self.matte_time = 0.0

    def delete(self) -> None:
        if self.feedback:
            self.feedback.delete()
            self.feedback = None
        for fb in self.matte:
            fb.delete()
        self.matte, self.matte_serial = [], -1
        for fb in self.ring:
            fb.delete()
        self.ring = []
        self.pos, self.count = -1, 0


class _SourceGPU:
    """GPU state for one clip (or the library preview): planes + processing framebuffers."""

    def __init__(self):
        self.own_planes = _Planes()
        self.planes: _Planes = self.own_planes
        self.pp: PingPong | None = None
        self.result: Texture | None = None
        self.fx: dict[str, _FxState] = {}
        self.processed_serial = -2

    @property
    def meta(self) -> FrameData | None:
        return self.planes.meta

    @property
    def src_size(self) -> tuple[int, int]:
        return self.planes.size

    def work_size(self) -> tuple[int, int]:
        w, h = self.planes.size
        k = min(1.0, MAX_LAYER_DIM / max(w, h, 1))
        return max(1, int(w * k)), max(1, int(h * k))

    def delete(self) -> None:
        self.own_planes.delete()
        self.planes = self.own_planes
        if self.pp:
            self.pp.delete()
            self.pp = None
        for st in self.fx.values():
            st.delete()
        self.fx.clear()
        self.result = None


class _TapGPU:
    """Framebuffer + PBO ring for one FrameTap."""

    RING = 3

    def __init__(self):
        self.fb: Framebuffer | None = None
        self.pbos: list[int] = []
        self.pending: list[tuple[int, object, float, int, int]] = []   # (pbo index, fence, t, w, h)
        self.next = 0
        self.size = (0, 0)
        self.nv12 = False

    def ensure(self, w: int, h: int, nv12: bool = False) -> None:
        if self.size == (w, h) and self.fb is not None and self.nv12 == nv12:
            return
        self.delete()
        self.nv12 = nv12
        self.fb = Framebuffer(w, h * 3 // 2) if nv12 else Framebuffer(w, h)
        nbytes = w * (h * 3 // 2) if nv12 else w * h * 4
        self.pbos = [int(b) for b in np.atleast_1d(GL.glGenBuffers(self.RING))]
        for b in self.pbos:
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, b)
            GL.glBufferData(GL.GL_PIXEL_PACK_BUFFER, nbytes, None, GL.GL_STREAM_READ)
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)
        self.size = (w, h)

    def delete(self) -> None:
        for _, fence, *_ in self.pending:
            GL.glDeleteSync(fence)
        self.pending = []
        if self.pbos:
            GL.glDeleteBuffers(len(self.pbos), self.pbos)
            self.pbos = []
        if self.fb:
            self.fb.delete()
            self.fb = None
        self.size = (0, 0)


class RenderEngine(QObject):
    frame_rendered = Signal()
    error = Signal(str)

    def __init__(self, session: Session, playback: PlaybackManager, parent=None):
        super().__init__(parent)
        self.session = session
        self.playback = playback
        self.modulation = None       # ModulationEngine (set by Services)
        self.matting = MATTING       # person masks for live inputs (Person Cutout)
        self._matte_check = 0.0
        self._ctx: QOpenGLContext | None = None
        self._surface: QOffscreenSurface | None = None
        self._clips: dict[str, _SourceGPU] = {}        # clip uid -> gpu
        self._shared: dict[str, _Planes] = {}          # live input share key -> planes
        self._layer_fb: dict[str, Framebuffer] = {}    # layer uid -> canvas
        self._layer_valid: set[str] = set()     # canvas rendered this frame (may be empty)
        self._layer_drawn: set[str] = set()     # canvas has content
        self._layer_blend: dict[str, str] = {}
        self._layer_opacity: dict[str, float] = {}
        self._preview = _SourceGPU()
        self._comp: PingPong | None = None
        self._master_fx: dict[str, _FxState] = {}   # composition effects state
        self._out: PingPong | None = None
        self.flash_guards = {"composition": FlashGuard("composition"), "output": FlashGuard("output")}
        self._effect_programs: dict[str, Program | None] = {}
        self._prewarm: list | None = None
        self._started_at = time.perf_counter()
        self._resources: dict[tuple[str, str], tuple] = {}
        self._taps: list = []
        self._tap_gpu: dict[str, _TapGPU] = {}
        self._fence = None
        self._t0 = time.perf_counter()
        self._frame = 0
        self._last_now = time.perf_counter()
        self.fx_ctx: dict = {}
        # Deadline-driven single-shot timer: keeps a steady frame rate regardless of render time.
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._period = 1 / 60
        self._next_deadline = 0.0
        self._running = False
        self.fps = 0.0
        self.frame_ms = 0.0
        self._fps_count = 0
        self._fps_t = time.perf_counter()
        self._ms_acc = 0.0
        self.extra_layers: set[str] = set()   # layers to render although not composited

    # --- lifecycle ---------------------------------------------------------
    def initialize(self) -> bool:
        self._ctx = QOpenGLContext(self)
        share = QOpenGLContext.globalShareContext()
        if share is not None:
            self._ctx.setShareContext(share)
        if not self._ctx.create():
            self.error.emit("Could not create an OpenGL 3.3 context")
            return False
        self._surface = QOffscreenSurface()
        self._surface.setFormat(self._ctx.format())
        self._surface.create()
        if not self._ctx.makeCurrent(self._surface):
            self.error.emit("Could not activate OpenGL context")
            return False
        fmt = self._ctx.format()
        log.info("OpenGL %d.%d %s | %s", fmt.majorVersion(), fmt.minorVersion(),
                 GL.glGetString(GL.GL_RENDERER).decode(errors="replace"),
                 GL.glGetString(GL.GL_VERSION).decode(errors="replace"))
        self._vao = int(GL.glGenVertexArrays(1))
        self._poly_vao = int(GL.glGenVertexArrays(1))
        self._poly_vbo = int(GL.glGenBuffers(1))
        GL.glBindVertexArray(self._poly_vao)
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._poly_vbo)
        GL.glEnableVertexAttribArray(0)
        GL.glVertexAttribPointer(0, 2, GL.GL_FLOAT, GL.GL_FALSE, 0, None)
        GL.glBindVertexArray(0)
        self._convert = Program(shaders.QUAD_VS, shaders.CONVERT_FS)
        self._unpremultiply = Program(shaders.QUAD_VS, shaders.UNPREMULTIPLY_FS)
        self._composite = Program(shaders.QUAD_VS, shaders.COMPOSITE_FS)
        self._matte_smooth = Program(shaders.QUAD_VS, shaders.MATTE_SMOOTH_FS)
        self._layer_prog = Program(shaders.QUAD_VS, shaders.LAYER_FS)
        self._tap_prog = Program(shaders.QUAD_VS, shaders.TAP_FS)
        self._tap_nv12_prog = Program(shaders.QUAD_VS, shaders.TAP_NV12_FS)
        self._surface_prog = Program(shaders.SURFACE_VS, shaders.SURFACE_FS)
        self._black = Texture(1, 1)
        self._black.upload(np.array([0, 0, 0, 255], np.uint8))
        self._ctx.doneCurrent()
        self.start()
        return True

    def start(self) -> None:
        self._running = True
        self._started_at = time.perf_counter()
        self._next_deadline = time.perf_counter()
        self._timer.start(0)

    def stop(self) -> None:
        self._running = False
        self._timer.stop()

    def _tick(self) -> None:
        self.render()
        if not self._running:
            return
        now = time.perf_counter()
        self._next_deadline += self._period
        if self._next_deadline < now - self._period:   # fell behind: don't try to catch up
            self._next_deadline = now
        if self._next_deadline - now > max(PREWARM_MIN_SPARE_S, 0.5 * self._period):
            self._prewarm_one()
            now = time.perf_counter()
        self._timer.start(max(0, int((self._next_deadline - now) * 1000)))

    def shutdown(self) -> None:
        self.stop()
        if self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return
        for gpu in self._clips.values():
            gpu.delete()
        for planes in self._shared.values():
            planes.delete()
        for fb in self._layer_fb.values():
            fb.delete()
        for tg in self._tap_gpu.values():
            tg.delete()
        self._preview.delete()
        for st in self._master_fx.values():
            st.delete()
        self._master_fx.clear()
        for pp in (self._comp, self._out):
            if pp:
                pp.delete()
        for guard in self.flash_guards.values():
            guard.delete()
        FlashGuard.release_shared()
        for prog in self._effect_programs.values():
            if prog:
                prog.delete()
        for res in self._resources.values():
            if res and res[0]:
                res[0].delete()
        self._ctx.doneCurrent()

    def set_fps_limit(self, fps: float) -> None:
        self._period = 1.0 / max(1.0, fps)

    @property
    def fps_limit(self) -> float:
        return 1.0 / self._period

    @property
    def frame_rate_factor(self) -> float:
        """Length of one rendered frame in 1/60 s units: frame-based effects scale their per-frame steps
        by it so they look the same at every render rate."""
        return self._period * REFERENCE_FPS

    @property
    def time(self) -> float:
        return time.perf_counter() - self._t0

    # --- taps (recording / NDI) ---------------------------------------------
    def add_tap(self, tap) -> None:
        if tap not in self._taps:
            tap.next_due = 0.0
            self._taps.append(tap)

    def remove_tap(self, tap) -> None:
        if tap in self._taps:
            self._taps.remove(tap)
        # GPU objects are released on the next render (needs the context)

    # --- texture access for views -----------------------------------------
    def composition_texture(self):
        return (self._comp.front.texture.id, self._comp.width, self._comp.height) if self._comp else None

    def output_texture(self):
        return (self._out.front.texture.id, self._out.width, self._out.height) if self._out else None

    def preview_texture(self):
        p = self._preview
        if p.result is None or self.playback.preview_source is None:
            return None
        w, h = p.work_size()
        return p.result.id, w, h

    def layer_texture(self, layer_id: str):
        """The layer canvas (composition sized, transform applied)."""
        fb = self._layer_fb.get(layer_id)
        if fb is None or layer_id not in self._layer_valid:
            return None
        return fb.texture.id, fb.width, fb.height

    def clip_texture(self, clip_uid: str):
        """A clip after its effect chain (source size, no transform)."""
        gpu = self._clips.get(clip_uid)
        if gpu is None or gpu.result is None:
            return None
        w, h = gpu.work_size()
        return gpu.result.id, w, h

    def clip_source_size(self, clip_uid: str) -> tuple[int, int] | None:
        gpu = self._clips.get(clip_uid)
        return gpu.work_size() if gpu is not None and gpu.meta is not None else None

    def wait_gpu(self) -> None:
        """Called by views (in their own context) before sampling engine textures."""
        if self._fence is not None:
            try:
                GL.glWaitSync(self._fence, 0, GL.GL_TIMEOUT_IGNORED)
            except Exception:  # noqa: BLE001
                pass

    # --- shader programs ------------------------------------------------------
    def _effect_program(self, defn: EffectDefinition) -> Program | None:
        if defn.id not in self._effect_programs:
            try:
                self._effect_programs[defn.id] = Program(shaders.QUAD_VS, shaders.effect_fragment_source(defn))
            except ShaderError as exc:
                log.error("Effect '%s' failed to compile:\n%s", defn.id, exc)
                self.error.emit(f"Effect '{defn.name}' failed to compile")
                self._effect_programs[defn.id] = None
        return self._effect_programs[defn.id]

    def _prewarm_one(self) -> None:
        """Compile one not yet used effect shader in a frame's spare time.

        Effect shaders are otherwise compiled on first use (~10 ms each on an iGPU), which shows up as a
        hitch exactly when the VJ adds an effect live. After start-up all of them are compiled in the
        background, one per frame, only while the frame budget has room for it.
        """
        if self._prewarm is None:
            if time.perf_counter() - self._started_at < PREWARM_DELAY_S:
                return
            from lumina.effects.base import all_effects
            self._prewarm = [d for d in all_effects() if d.id not in self._effect_programs]
        if not self._prewarm or self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return
        defn = self._prewarm.pop()
        if defn.id not in self._effect_programs:
            self._effect_program(defn)

    def compile_effect(self, defn: EffectDefinition) -> bool:
        """Compile an effect immediately (used by tests and plugin validation)."""
        if self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return False
        try:
            return self._effect_program(defn) is not None
        finally:
            self._ctx.doneCurrent()

    def _draw_quad(self) -> None:
        GL.glBindVertexArray(self._vao)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)

    def _resource(self, loader_name: str, path: str):
        """(Texture, info) for a FILE parameter, cached by path + mtime; None if unavailable."""
        if not path:
            return None
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None
        key = (loader_name, path)
        cached = self._resources.get(key)
        if cached is not None and cached[2] == mtime:
            return cached if cached[0] is not None else None
        if cached is not None and cached[0] is not None:
            cached[0].delete()
        loader = get_loader(loader_name)
        try:
            img, info = loader(path)
            tex = Texture(img.shape[1], img.shape[0])
            tex.upload(np.ascontiguousarray(img))
            self._resources[key] = (tex, info, mtime)
        except Exception as exc:  # noqa: BLE001
            log.warning("Cannot load %s: %s", path, exc)
            self.error.emit(f"Cannot load {os.path.basename(path)}: {exc}")
            self._resources[key] = (None, None, mtime)
            return None
        return self._resources[key]

    # --- parameter values (with modulation) --------------------------------------
    def _mod(self, address: str, base, spec):
        mod = self.modulation
        return mod.apply(address, base, spec) if mod is not None and mod.has(address) else base

    def _effect_values(self, inst) -> dict:
        mod = self.modulation
        if mod is None or not mod.has_prefix(f"fx:{inst.uid}:"):
            return inst.values
        defn = inst.definition
        return {spec.name: mod.apply(f"fx:{inst.uid}:{spec.name}", inst.values.get(spec.name, spec.default), spec)
                for spec in defn.params}

    def _transform_values(self, clip) -> dict:
        values = clip.transform.values()
        mod = self.modulation
        if mod is not None and mod.has_prefix(f"clip:{clip.uid}:transform."):
            for name, spec in TRANSFORM_SPECS.items():
                values[name] = mod.apply(f"clip:{clip.uid}:transform.{name}", values[name], spec)
        return values

    # --- source processing -----------------------------------------------------
    def _set_uniform(self, prog: Program, name: str, value) -> None:
        if isinstance(value, (bool, int, np.integer)):
            prog.set_int(name, int(value))
        elif isinstance(value, (tuple, list)):
            if len(value) == 2:
                prog.set_vec2(name, *value)
            elif len(value) == 3:
                prog.set_vec3(name, *value)
            elif len(value) == 4:
                prog.set_vec4(name, *value)
        else:
            prog.set_float(name, float(value))

    def _planes_for(self, gpu: _SourceGPU, share_key: str | None) -> "_Planes":
        if share_key:
            planes = self._shared.get(share_key)
            if planes is None:
                planes = self._shared[share_key] = _Planes()
            gpu.planes = planes
            planes.used = self._last_now
        else:
            gpu.planes = gpu.own_planes
        return gpu.planes

    def _draw_converted(self, planes: "_Planes", premultiply: bool = False) -> None:
        """Draw uploaded planes (YUV / NV12 / RGBA) as RGBA into the bound framebuffer / viewport."""
        prog = self._convert
        prog.use()
        prog.set_int("u_premul", 1 if premultiply else 0)
        prog.set_int("u_flip", 0)
        fmt = planes.fmt
        if fmt in (YUV420, NV12):
            coef, coef2 = shaders.YUV_COEFFS[(planes.meta.bt709, planes.meta.full_range)]
            prog.set_int("u_mode", 1 if fmt == YUV420 else 2)
            prog.set_vec4("u_coef", *coef)
            prog.set_vec2("u_coef2", *coef2)
        else:
            prog.set_int("u_mode", 3 if fmt in (RGBX, BGRX) else 0)
        for unit, tex in enumerate(planes.textures):
            tex.bind(unit)
            prog.set_int(f"u_tex{unit}", unit)
        self._draw_quad()

    def _process_source(self, gpu: _SourceGPU, frame: FrameData | None, effects, share_key: str | None = None,
                        matte=None) -> None:
        """matte: None (effects get no person mask), a MatteResult whose frame is `frame`, or False (the model
        delivers nothing at the moment)."""
        self._planes_for(gpu, share_key)
        if frame is not None:
            gpu.planes.upload(frame)
            if frame.mix_from is not None:
                gpu.planes.aux().upload(frame.mix_from)
        if gpu.meta is None:
            gpu.result = None
            return
        w, h = gpu.work_size()
        if gpu.pp is None or not gpu.pp.matches(w, h):
            for st in gpu.fx.values():
                st.delete()
            gpu.fx.clear()
        gpu.pp = ensure_pingpong(gpu.pp, w, h)
        pp = gpu.pp

        # 1) colour conversion into the working framebuffer
        pp.back.bind()
        mixing = frame if frame is not None else gpu.meta
        aux = gpu.planes.aux() if mixing.mix_from is not None and mixing.mix < 1.0 else None
        if aux is not None and aux.meta is not None:
            # cross-fade: outgoing frame aspect-fit underneath, incoming frame blended on top; premultiplied
            # and over transparent, so that lower layers stay visible through both clips and beside them
            GL.glClearColor(0.0, 0.0, 0.0, 0.0)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            aw, ah = aux.size
            k = min(w / max(aw, 1), h / max(ah, 1))
            vw, vh = max(1, round(aw * k)), max(1, round(ah * k))
            GL.glViewport((w - vw) // 2, (h - vh) // 2, vw, vh)
            self._draw_converted(aux, premultiply=True)
            GL.glViewport(0, 0, w, h)
            GL.glEnable(GL.GL_BLEND)
            GL.glBlendColor(0.0, 0.0, 0.0, max(0.0, min(1.0, float(mixing.mix))))
            GL.glBlendFunc(GL.GL_CONSTANT_ALPHA, GL.GL_ONE_MINUS_CONSTANT_ALPHA)
            try:
                self._draw_converted(gpu.planes, premultiply=True)
            finally:
                GL.glDisable(GL.GL_BLEND)
            pp.swap()
            pp.back.bind()
            self._unpremultiply.use()
            self._unpremultiply.set_int("u_flip", 0)
            self._unpremultiply.set_int("u_tex", 0)
            pp.front.texture.bind(0)
            self._draw_quad()
        else:
            self._draw_converted(gpu.planes)
        pp.swap()

        # 2) effect chain
        ctx = self.fx_ctx
        if matte is not None:
            if matte and gpu.planes.mask is None:
                gpu.planes.mask = _Planes()
            if matte:
                gpu.planes.mask.upload(matte.mask)       # shared like the frame: once per new mask
            ctx = {**ctx, "matte": (gpu.planes.mask, matte) if matte else False}
        self._apply_effects(pp, effects, gpu.fx, ctx)
        gpu.result = pp.front.texture

    def _apply_effects(self, pp: PingPong, effects, fx_states: dict, ctx: dict) -> None:
        """Run an effect chain on pp.front (ping-pong). fx_states keeps feedback / history state per
        effect uid and is pruned to the effects of this chain."""
        w, h = pp.width, pp.height
        alive = set()
        for inst in effects:
            defn = inst.definition
            if not inst.enabled or defn is None:
                continue
            eprog = self._effect_program(defn)
            if eprog is None:
                continue
            values = self._effect_values(inst)
            extra = defn.prepare(values, ctx) if defn.prepare else {}
            state = None
            matte = ctx.get("matte") if defn.matte else None
            if defn.feedback or defn.history or matte:
                alive.add(inst.uid)
                state = fx_states.get(inst.uid)
                if state is None:
                    state = fx_states[inst.uid] = _FxState()
            mask_tex = self._smoothed_matte(state, *matte, float(values.get("smoothing", 0.0))) if matte else None
            eprog.use()
            eprog.set_int("u_flip", 0)
            eprog.set_int("u_tex", 0)
            if defn.matte:
                (mask_tex or self._black).bind(MATTE_UNIT)
                eprog.set_int("u_matte", MATTE_UNIT)
                eprog.set_int("u_matte_state", 1 if matte else (2 if matte is False else 0))
            eprog.set_vec2("u_resolution", w, h)
            eprog.set_vec2("u_texel", 1.0 / w, 1.0 / h)
            eprog.set_float("u_time", ctx.get("t", self.time))
            eprog.set_float("u_beat", ctx.get("beat", 0.0))
            eprog.set_float("u_bpm", ctx.get("bpm", 120.0))
            audio = ctx.get("audio", {})
            eprog.set_vec4("u_audio", audio.get("bass", 0.0), audio.get("mid", 0.0), audio.get("high", 0.0),
                           audio.get("volume", 0.0))
            eprog.set_float("u_rand", ctx.get("rand", 0.0))
            eprog.set_float("u_rate", ctx.get("rate", 1.0))
            unit = 8
            for spec in defn.params:
                value = values.get(spec.name, spec.default)
                name = f"p_{spec.name}"
                if spec.kind == "float":
                    eprog.set_float(name, value)
                elif spec.kind == "color":
                    eprog.set_vec3(name, *value)
                elif spec.kind == FILE:
                    res = self._resource(spec.loader, value)
                    eprog.set_int(f"{name}_ok", 1 if res else 0)
                    (res[0] if res else self._black).bind(unit)
                    eprog.set_int(name, unit)
                    eprog.set_vec4(f"{name}_info", *(res[1] if res else (0.0, 0.0, 0.0, 0.0)))
                    unit += 1
                else:
                    eprog.set_int(name, int(value))
            hist = extra.pop("_hist", None) if extra else None
            for k, v in (extra or {}).items():
                self._set_uniform(eprog, k, v)
            if state is not None and defn.history:
                self._push_history(state, pp.front, defn.history)
                for i, delay in enumerate((hist or [])[:defn.history_taps]):
                    fb = self._history_frame(state, int(delay))
                    fb.texture.bind(2 + i)
                    eprog.set_int(f"u_hist{i}", 2 + i)
            if state is not None and defn.feedback:
                if state.feedback is None or (state.feedback.width, state.feedback.height) != (w, h):
                    if state.feedback:
                        state.feedback.delete()
                    state.feedback = Framebuffer(w, h)
                    _blit(pp.front, state.feedback)
                state.feedback.texture.bind(1)
                eprog.set_int("u_prev", 1)
            for p in range(max(1, defn.passes)):
                pp.back.bind()
                eprog.set_int("u_pass", p)
                pp.front.texture.bind(0)
                self._draw_quad()
                pp.swap()
            if state is not None and defn.feedback:
                _blit(pp.front, state.feedback)
        for uid in [u for u in fx_states if u not in alive]:
            fx_states.pop(uid).delete()

    def _smoothed_matte(self, state: _FxState, planes: "_Planes", result, smoothing: float) -> Texture:
        """Mask blended with the previous masks of this effect. Advances once per new mask, not per rendered
        frame, so the look does not depend on the render rate."""
        raw = planes.textures[0]
        if smoothing <= 0.0:
            state.matte_serial = -1
            return raw
        if state.matte and (state.matte[0].width, state.matte[0].height) != (raw.width, raw.height):
            for fb in state.matte:
                fb.delete()
            state.matte, state.matte_serial = [], -1
        if not state.matte:
            state.matte = [Framebuffer(raw.width, raw.height, internal=GL.GL_R16F) for _ in range(2)]
            for fb in state.matte:          # new textures hold leftovers of the graphics memory
                fb.bind()
                GL.glClearColor(0.0, 0.0, 0.0, 0.0)
                GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        if state.matte_serial != result.mask.serial:
            dt = result.time - state.matte_time
            fresh = state.matte_serial < 0 or not 0.0 < dt < 1.0
            state.matte.reverse()
            state.matte[0].bind()
            prog = self._matte_smooth
            prog.use()
            prog.set_int("u_flip", 0)
            prog.set_int("u_tex", 0)
            prog.set_int("u_prev", 1)
            prog.set_float("u_keep", 0.0 if fresh else smoothing ** (dt / MATTE_REF_S))
            state.matte[1].texture.bind(1)
            raw.bind(0)
            self._draw_quad()
            state.matte_serial, state.matte_time = result.mask.serial, result.time
        return state.matte[0].texture

    def _matte_requests(self, needed: dict, sources: dict, frames: dict) -> dict:
        """share key -> (MatteResult or False) of the live inputs whose clips cut out people."""
        rates: dict[str, float] = {}
        for uid, clip in needed.items():
            key = getattr(sources.get(uid), "share_key", None)
            if not key:
                continue
            for inst in clip.effects:
                if inst.enabled and inst.definition is not None and inst.definition.matte:
                    rate = float(self._effect_values(inst).get("rate", 30))
                    rates[key] = max(rates.get(key, 0.0), rate)
        done = {}
        for uid in needed:
            src = sources.get(uid)
            key = getattr(src, "share_key", None)
            if key in rates and key not in done:
                done[key] = self.matting.submit(key, frames.get(uid), rates[key]) or False
        if self._last_now - self._matte_check > 2.0:       # prepare the model before a clip needs it
            self._matte_check = self._last_now
            if not rates and any(i.enabled and i.definition is not None and i.definition.matte
                                 for _, _, clip in self.session.layers.all_clips() for i in clip.effects):
                self.matting.warm_up()
        return done

    def _push_history(self, state: _FxState, src: Framebuffer, length: int) -> None:
        if state.ring and (state.ring[0].width, state.ring[0].height) != (src.width, src.height):
            for fb in state.ring:
                fb.delete()
            state.ring, state.pos, state.count = [], -1, 0
        while len(state.ring) < length:
            state.ring.append(Framebuffer(src.width, src.height))
        state.pos = (state.pos + 1) % length
        _blit(src, state.ring[state.pos])
        state.count = min(state.count + 1, length)

    def _history_frame(self, state: _FxState, delay: int) -> Framebuffer:
        delay = max(0, min(delay, state.count - 1))
        return state.ring[(state.pos - delay) % len(state.ring)]

    # --- rendering -------------------------------------------------------------
    def render(self) -> None:
        if self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return
        t_start = time.perf_counter()
        try:
            if getattr(self.playback, "_pending", False):
                self.playback.sync()
            now = time.perf_counter()
            dt = now - self._last_now
            self._last_now = now
            self._frame += 1
            mctx = self.modulation.update(now) if self.modulation is not None else {
                "beat": self.session.clock.beat(now), "bpm": self.session.clock.bpm, "audio": {}}
            self.fx_ctx = {"t": now - self._t0, "dt": dt, "rate": self.frame_rate_factor, "beat": mctx["beat"], "bpm": mctx["bpm"],
                           "audio": mctx.get("audio", {}), "frame": self._frame, "rand": random.random(),
                           "strobe_limit_hz": self.session.strobe_limit_hz}
            for layer in self.session.layers:
                layer.update_transition(now)
            GL.glDisable(GL.GL_BLEND)
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glDisable(GL.GL_STENCIL_TEST)
            GL.glDisable(GL.GL_SCISSOR_TEST)
            plans = self._plan_layers(now)
            self._render_clips(plans)
            self._render_preview()
            self._render_layer_canvases(plans)
            self._render_composition()
            self._render_master_effects()
            self._apply_flash_guard("composition", self._comp, now)
            self._render_output()
            self._apply_flash_guard("output", self._out, now)
            self._process_taps(now)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            GL.glBindVertexArray(0)
            if self._fence is not None:
                GL.glDeleteSync(self._fence)
            self._fence = GL.glFenceSync(GL.GL_SYNC_GPU_COMMANDS_COMPLETE, 0)
            GL.glFlush()
        except Exception as exc:  # noqa: BLE001 - never let a GL error kill the timer loop
            log.exception("Render error")
            self.error.emit(f"Render error: {exc}")
        finally:
            self._ctx.doneCurrent()
        self._update_stats(time.perf_counter() - t_start)
        self.frame_rendered.emit()

    def _apply_flash_guard(self, name: str, pp: PingPong | None, now: float) -> None:
        guard = self.flash_guards[name]
        mapping = self.session.mapping
        # without mapping surfaces the output is only the (already guarded) composition fitted to the canvas:
        # a second guard in series would add its own, phase-shifted 1 s window and damp more than needed
        redundant = name == "output" and (not mapping.enabled or not len(mapping))
        if pp is None or redundant or not getattr(self.session, "flash_guard", True):
            if guard._size != (0, 0):
                guard.reset()          # starts fresh when switched on again
            return
        guard.process(pp.front, pp.back, now - self._t0, self.session.strobe_limit_hz)
        pp.swap()

    @property
    def flash_guard_active(self) -> bool:
        return any(g.active for g in self.flash_guards.values())

    def _update_stats(self, dt: float) -> None:
        self._fps_count += 1
        self._ms_acc += dt
        now = time.perf_counter()
        if now - self._fps_t >= 1.0:
            self.fps = self._fps_count / (now - self._fps_t)
            self.frame_ms = 1000 * self._ms_acc / self._fps_count
            self._fps_count, self._ms_acc, self._fps_t = 0, 0.0, now

    def _needed_layers(self) -> set[str]:
        needed = set(self.extra_layers)
        for layer in self.session.layers:
            if layer.visible and layer.opacity > 0:
                needed.add(layer.uid)
        mapping = self.session.mapping
        if mapping.enabled and not mapping.test_pattern:
            needed.update(s.source for s in mapping.surfaces if s.enabled and s.source != COMPOSITION)
        current = self.session.layers.current
        if current is not None:
            needed.add(current.uid)
        for tap in self._taps:
            if tap.source.startswith("layer:"):
                needed.add(tap.source[6:])
        return needed

    def _plan_layers(self, now: float) -> dict:
        """layer uid -> dict(a, b, wa, wb, mode, progress, color) describing the layer canvas."""
        plans = {}
        xf = self.session.crossfader
        needed = self._needed_layers()
        for layer in self.session.layers:
            if layer.uid not in needed:
                continue
            if xf.enabled:
                pos = self._mod("global:crossfader", xf.position, _XFADE)
                wa, wb = xf.weights(pos)
                plan = dict(a=layer.clip_at(xf.column_a), b=layer.clip_at(xf.column_b), wa=wa, wb=wb,
                            mode=0, progress=pos, color=(0.0, 0.0, 0.0))
            else:
                p = layer.transition_progress(now)
                if p is not None and p < 1.0:
                    kind = layer.transition_kind
                    plan = dict(a=layer.transition_from, b=layer.active_clip, wa=1.0 - p, wb=p,
                                mode=_TRANSITION_MODE.get(kind, 0), progress=p,
                                color=(1.0, 1.0, 1.0) if kind == "Fade to White" else (0.0, 0.0, 0.0))
                    if plan["mode"] != 0:
                        plan["wa"] = plan["wb"] = 1.0
                else:
                    plan = dict(a=layer.active_clip, b=None, wa=1.0, wb=0.0, mode=0, progress=1.0,
                                color=(0.0, 0.0, 0.0))
            plans[layer.uid] = (layer, plan)
        return plans

    def _render_clips(self, plans: dict) -> None:
        needed: dict[str, object] = {}
        for layer, plan in plans.values():
            for key in ("a", "b"):
                clip = plan[key]
                if clip is not None:
                    needed[clip.uid] = clip
        preview_uid = self.playback.preview_clip_uid
        if preview_uid:
            found = self.session.layers.find_clip(preview_uid)
            if found:
                needed[preview_uid] = found[0].clips[found[1]]
        sources = self.playback.sources()
        for uid in [u for u in self._clips if u not in sources]:
            self._clips.pop(uid).delete()
        work, jobs, staged = [], [], []
        frames = {uid: src.current_frame() for uid, src in sources.items()}   # always poll so decoders keep advancing
        mattes = self._matte_requests(needed, sources, frames)
        for uid, src in sources.items():
            frame = frames[uid]
            clip = needed.get(uid)
            if clip is None:
                continue
            gpu = self._clips.get(uid)
            if gpu is None:
                gpu = self._clips[uid] = _SourceGPU()
            share_key = getattr(src, "share_key", None)
            matte = None
            if share_key in mattes and any(i.enabled and i.definition is not None and i.definition.matte
                                           for i in clip.effects):
                matte = mattes[share_key]
                if matte:           # the picture the mask was made from; other clips keep the newest one
                    frame, share_key = matte.frame, f"{share_key}#matte"
            planes = self._planes_for(gpu, share_key)
            if frame is not None:
                for fr, aux in ((frame, False), (frame.mix_from, True)):
                    if fr is None:
                        continue
                    pl = planes.aux() if aux else planes      # resolved only now (never a stale object)
                    j = pl.begin_upload(fr)
                    if j:
                        jobs.extend(j)
                        staged.append(pl)
            work.append((gpu, frame, clip, share_key, matte))
        _copy_jobs(jobs)                        # memcpy into all mapped PBOs, then queue the uploads
        for planes in staged:
            planes.finish_upload()
        for gpu, frame, clip, share_key, matte in work:
            self._process_source(gpu, frame, clip.effects, share_key, matte)
        for key in [k for k, p in self._shared.items() if p.used < self._last_now]:
            self._shared.pop(key).delete()

    def _render_preview(self) -> None:
        src = self.playback.preview_source
        if src is None:
            if self._preview.meta is not None:
                self._preview.delete()
            return
        self._process_source(self._preview, src.current_frame(), ())

    def _clip_input(self, clip, comp_size):
        """(texture, inverse matrix, weight factor) of a clip for the layer shader, or None."""
        if clip is None:
            return None
        gpu = self._clips.get(clip.uid)
        if gpu is None or gpu.result is None:
            return None
        inv = inverse_uv_matrix(self._transform_values(clip), gpu.work_size(), comp_size, clip.fit_mode)
        if inv is None:
            return None
        opacity = self._mod(f"clip:{clip.uid}:opacity", clip.opacity, _OPACITY)
        return gpu.result, inv, opacity

    def _render_layer_canvases(self, plans: dict) -> None:
        cw, ch = self.session.composition_size
        alive = {l.uid for l in self.session.layers}
        for uid in [u for u in self._layer_fb if u not in alive]:
            self._layer_fb.pop(uid).delete()
        for cache in (self._layer_blend, self._layer_opacity):
            for uid in [u for u in cache if u not in alive]:
                cache.pop(uid)
        self._layer_valid.clear()
        self._layer_drawn.clear()
        prog = self._layer_prog
        for uid, (layer, plan) in plans.items():
            a = self._clip_input(plan["a"], (cw, ch))
            b = self._clip_input(plan["b"], (cw, ch))
            fb = self._layer_fb.get(uid)
            if fb is None or (fb.width, fb.height) != (cw, ch):
                if fb:
                    fb.delete()
                fb = self._layer_fb[uid] = Framebuffer(cw, ch)
            fb.bind()
            GL.glClearColor(0.0, 0.0, 0.0, 0.0)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            if a is None and b is None and plan["mode"] == 0:
                self._layer_valid.add(uid)
                continue
            prog.use()
            prog.set_int("u_flip", 0)
            for unit, (inp, key) in enumerate(((a, "A"), (b, "B"))):
                if inp is None:
                    self._black.bind(unit)
                    prog.set_int(f"u_has{key}", 0)
                    prog.set_mat3(f"u_inv{key}", _IDENTITY)
                else:
                    inp[0].bind(unit)
                    prog.set_int(f"u_has{key}", 1)
                    prog.set_mat3(f"u_inv{key}", inp[1])
                prog.set_int(f"u_tex{key}", unit)
            prog.set_float("u_wA", plan["wa"] * (a[2] if a else 0.0))
            prog.set_float("u_wB", plan["wb"] * (b[2] if b else 0.0))
            prog.set_int("u_mode", plan["mode"])
            prog.set_float("u_progress", plan["progress"])
            prog.set_vec3("u_color", *plan["color"])
            self._draw_quad()
            self._layer_valid.add(uid)
            self._layer_drawn.add(uid)
            target = plan["b"] if plan["b"] is not None and plan["wb"] >= plan["wa"] else plan["a"]
            self._layer_blend[uid] = target.blend_mode if target is not None and target.blend_mode else \
                layer.blend_mode
            self._layer_opacity[uid] = self._mod(f"layer:{uid}:opacity", layer.opacity, _OPACITY)

    def _render_composition(self) -> None:
        cw, ch = self.session.composition_size
        self._comp = ensure_pingpong(self._comp, cw, ch)
        comp = self._comp
        comp.front.bind()
        GL.glClearColor(0.0, 0.0, 0.0, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        prog = self._composite
        prog.use()
        prog.set_int("u_flip", 0)
        prog.set_int("u_base", 0)
        prog.set_int("u_src", 1)
        prog.set_vec2("u_scale", 1.0, 1.0)
        for layer in self.session.layers.layers:
            uid = layer.uid
            if not layer.visible or uid not in self._layer_drawn:
                continue
            opacity = self._layer_opacity.get(uid, layer.opacity)
            if opacity <= 0:
                continue
            comp.back.bind()
            comp.front.texture.bind(0)
            self._layer_fb[uid].texture.bind(1)
            prog.set_float("u_opacity", opacity)
            prog.set_int("u_mode", blend_index(self._layer_blend.get(uid, layer.blend_mode)))
            self._draw_quad()
            comp.swap()

    def composition_effects(self) -> list:
        """Effects applied to the finished mix: the composition (master) chain, then the mix effects of
        every visible layer's active clip, bottom to top (a look follows its clip when columns switch)."""
        master = getattr(self.session, "master_fx", None)
        effects = list(master.effects) if master is not None else []
        for layer in self.session.layers.layers:
            clip = layer.active_clip
            if layer.visible and layer.opacity > 0 and clip is not None and clip.mix_fx.effects:
                effects.extend(clip.mix_fx.effects)
        return effects

    def _render_master_effects(self) -> None:
        """Composition effects (master chain + mix effects of active clips) on the finished mix."""
        effects = self.composition_effects()
        if not any(e.enabled and e.definition is not None for e in effects):
            for st in self._master_fx.values():
                st.delete()
            self._master_fx.clear()
            return
        self._apply_effects(self._comp, effects, self._master_fx, self.fx_ctx)

    # --- effect thumbnails ---------------------------------------------------------
    def render_effect_thumbnail(self, image: np.ndarray, effects, work_size: tuple[int, int],
                                out_size: tuple[int, int]) -> np.ndarray | None:
        """Process a still RGBA image (h, w, 4 uint8) with an effect chain and return the result as an
        RGBA array of out_size. The chain runs at work_size (the clip's processing resolution) so
        pixel-based parameters look like in the real output; the result is scaled down afterwards.
        Time-based effects are frozen at t = 2 s. Used for the clip grid thumbnails."""
        if self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return None
        tex = pp = out = None
        states: dict[str, _FxState] = {}
        try:
            ih, iw = image.shape[:2]
            w, h = max(1, int(work_size[0])), max(1, int(work_size[1]))
            k = min(1.0, MAX_LAYER_DIM / max(w, h))
            w, h = max(1, int(w * k)), max(1, int(h * k))
            ow, oh = max(1, int(out_size[0])), max(1, int(out_size[1]))
            GL.glDisable(GL.GL_BLEND)
            GL.glDisable(GL.GL_DEPTH_TEST)
            GL.glDisable(GL.GL_STENCIL_TEST)
            GL.glDisable(GL.GL_SCISSOR_TEST)
            tex = Texture(iw, ih)
            tex.upload(np.ascontiguousarray(image))
            pp = PingPong(w, h)
            pp.back.bind()
            prog = self._convert
            prog.use()
            prog.set_int("u_flip", 0)
            prog.set_int("u_mode", 0)
            prog.set_int("u_premul", 0)
            tex.bind(0)
            prog.set_int("u_tex0", 0)
            self._draw_quad()
            pp.swap()
            ctx = {"t": 2.0, "dt": 1 / 60, "beat": 0.0, "bpm": self.session.clock.bpm, "audio": {},
                   "frame": 1, "rand": 0.5, "strobe_limit_hz": self.session.strobe_limit_hz}
            self._apply_effects(pp, effects, states, ctx)
            out = Framebuffer(ow, oh)
            _blit(pp.front, out)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, out.id)
            GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
            data = GL.glReadPixels(0, 0, ow, oh, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            return np.frombuffer(data, np.uint8).reshape(oh, ow, 4).copy()
        except Exception:  # noqa: BLE001 - a thumbnail must never break the UI
            log.exception("Effect thumbnail failed")
            return None
        finally:
            for st in states.values():
                st.delete()
            for obj in (tex, pp, out):
                if obj is not None:
                    obj.delete()
            GL.glBindVertexArray(0)
            self._ctx.doneCurrent()

    def _surface_source(self, source: str):
        if source == COMPOSITION:
            return self._comp.front.texture, self._comp.width, self._comp.height
        fb = self._layer_fb.get(source)
        if fb is None or source not in self._layer_valid:
            return None
        return fb.texture, fb.width, fb.height

    def _render_output(self) -> None:
        mapping = self.session.mapping
        ow, oh = mapping.canvas_size
        self._out = ensure_pingpong(self._out, ow, oh, stencil=True)
        out = self._out
        out.front.bind()
        GL.glClearColor(0.0, 0.0, 0.0, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        if not mapping.enabled or not len(mapping):
            # plain output: composition fitted into the output canvas
            out.back.bind()
            prog = self._composite
            prog.use()
            prog.set_int("u_flip", 0)
            prog.set_int("u_base", 0)
            prog.set_int("u_src", 1)
            self._black.bind(0)
            self._comp.front.texture.bind(1)
            prog.set_vec2("u_scale", *fit_scale(self._comp.width, self._comp.height, ow, oh, "fit"))
            prog.set_float("u_opacity", 1.0)
            prog.set_int("u_mode", 0)
            self._draw_quad()
            out.swap()
            return

        prog = self._surface_prog
        for index, surface in enumerate(mapping.surfaces):
            if not surface.enabled or len(surface.points) < 3:
                continue
            inv = surface.inverse_warp()
            if inv is None:
                continue
            src = None if mapping.test_pattern else self._surface_source(surface.source)
            if src is None and not mapping.test_pattern:
                continue
            out.copy_front_to_back()
            out.back.bind()
            verts = np.ascontiguousarray(surface.points, dtype=np.float32)
            GL.glBindVertexArray(self._poly_vao)
            GL.glBindBuffer(GL.GL_ARRAY_BUFFER, self._poly_vbo)
            GL.glBufferData(GL.GL_ARRAY_BUFFER, verts.nbytes, verts, GL.GL_STREAM_DRAW)
            # pass 1: stencil mask via even-odd triangle fan (handles concave polygons)
            GL.glEnable(GL.GL_STENCIL_TEST)
            GL.glClearStencil(0)
            GL.glClear(GL.GL_STENCIL_BUFFER_BIT)
            GL.glColorMask(GL.GL_FALSE, GL.GL_FALSE, GL.GL_FALSE, GL.GL_FALSE)
            GL.glStencilFunc(GL.GL_ALWAYS, 0, 0xFF)
            GL.glStencilOp(GL.GL_KEEP, GL.GL_KEEP, GL.GL_INVERT)
            prog.use()
            GL.glDrawArrays(GL.GL_TRIANGLE_FAN, 0, len(verts))
            # pass 2: draw content where the stencil is set
            GL.glColorMask(GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE, GL.GL_TRUE)
            GL.glStencilFunc(GL.GL_NOTEQUAL, 0, 0xFF)
            GL.glStencilOp(GL.GL_KEEP, GL.GL_KEEP, GL.GL_KEEP)
            prog.set_int("u_base", 0)
            prog.set_int("u_src", 1)
            out.front.texture.bind(0)
            prog.set_vec2("u_size", ow, oh)
            prog.set_mat3("u_inv", inv)
            prog.set_float("u_opacity", surface.opacity)
            prog.set_int("u_mode", blend_index(surface.blend_mode))
            if src is None:
                self._black.bind(1)
                prog.set_int("u_test", 1)
                prog.set_vec3("u_color", *SURFACE_COLORS[index % len(SURFACE_COLORS)])
                prog.set_vec2("u_scale", 1.0, 1.0)
            else:
                tex, tw, th = src
                tex.bind(1)
                prog.set_int("u_test", 0)
                qw, qh = quad_pixel_size(surface.warp, (ow, oh))
                prog.set_vec2("u_scale", *fit_scale(tw, th, qw, qh, surface.fit_mode))
            GL.glDrawArrays(GL.GL_TRIANGLE_FAN, 0, len(verts))
            GL.glDisable(GL.GL_STENCIL_TEST)
            out.swap()

    # --- taps -------------------------------------------------------------------
    def _tap_source(self, source: str):
        if source == "output":
            return (self._out.front.texture, self._out.width, self._out.height) if self._out else None
        if source == "composition":
            return (self._comp.front.texture, self._comp.width, self._comp.height) if self._comp else None
        if source.startswith("layer:"):
            return self._surface_source(source[6:])
        return None

    def _process_taps(self, now: float) -> None:
        live = {t.uid for t in self._taps}
        for uid in [u for u in self._tap_gpu if u not in live]:
            self._tap_gpu.pop(uid).delete()
        for tap in list(self._taps):
            tg = self._tap_gpu.get(tap.uid)
            if tg is None:
                tg = self._tap_gpu[tap.uid] = _TapGPU()
            self._collect_tap(tap, tg, block=False)
            if now < tap.next_due:
                continue
            period = 1.0 / max(tap.fps, 1.0)
            tap.next_due = now + period if tap.next_due == 0.0 or now - tap.next_due > period \
                else tap.next_due + period
            src = self._tap_source(tap.source)
            if src is None:
                continue
            tex, sw, sh = src
            w, h = (tap.width or sw), (tap.height or sh)
            if tap.nv12:
                w, h = max(2, w - w % 2), max(2, h - h % 2)
            tg.ensure(w, h, tap.nv12)
            if len(tg.pending) >= tg.RING:
                self._collect_tap(tap, tg, block=True)
            tg.fb.bind()
            if tap.nv12:
                prog = self._tap_nv12_prog
                prog.use()
                prog.set_vec2("u_size", float(w), float(h))
            else:
                prog = self._tap_prog
                prog.use()
                prog.set_int("u_flip", 0)
                prog.set_int("u_swap_rb", 1 if tap.bgra else 0)
            prog.set_int("u_tex", 0)
            prog.set_int("u_opaque", 1 if tap.opaque else 0)
            tex.bind(0)
            self._draw_quad()
            idx = tg.next
            tg.next = (tg.next + 1) % tg.RING
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, tg.pbos[idx])
            GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
            if tap.nv12:
                GL.glReadPixels(0, 0, w, h * 3 // 2, GL.GL_RED, GL.GL_UNSIGNED_BYTE, ctypes.c_void_p(0))
            else:
                GL.glReadPixels(0, 0, w, h, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, ctypes.c_void_p(0))
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)
            fence = GL.glFenceSync(GL.GL_SYNC_GPU_COMMANDS_COMPLETE, 0)
            tg.pending.append((idx, fence, now, w, h))

    def _collect_tap(self, tap, tg: _TapGPU, block: bool) -> None:
        while tg.pending:
            idx, fence, t, w, h = tg.pending[0]
            status = GL.glClientWaitSync(fence, GL.GL_SYNC_FLUSH_COMMANDS_BIT,
                                         50_000_000 if block else 0)
            if status not in (GL.GL_ALREADY_SIGNALED, GL.GL_CONDITION_SATISFIED):
                return
            tg.pending.pop(0)
            GL.glDeleteSync(fence)
            shape = (h * 3 // 2, w) if tg.nv12 else (h, w, 4)
            nbytes = int(np.prod(shape))
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, tg.pbos[idx])
            ptr = GL.glMapBufferRange(GL.GL_PIXEL_PACK_BUFFER, 0, nbytes, GL.GL_MAP_READ_BIT)
            frame = None
            if ptr:
                frame = np.empty(shape, np.uint8)
                base = ptr if isinstance(ptr, int) else ctypes.cast(ptr, ctypes.c_void_p).value
                _memmove_gil(frame.ctypes.data, base, nbytes)
            GL.glUnmapBuffer(GL.GL_PIXEL_PACK_BUFFER)
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)
            if frame is not None:
                try:
                    tap.callback(frame, t)
                except Exception:  # noqa: BLE001 - a consumer must not break rendering
                    log.exception("Frame tap consumer failed")
            block = False

    # --- diagnostics ---------------------------------------------------------
    def read_texture(self, which: str = "output") -> np.ndarray | None:
        """Read back a rendered texture as an RGBA array (tests / screenshots).

        which: "output", "composition", "layer:<uid>" or "clip:<uid>"."""
        if self._ctx is None or not self._ctx.makeCurrent(self._surface):
            return None
        try:
            fbo_id, w, h = None, 0, 0
            pp = {"output": self._out, "composition": self._comp}.get(which)
            if pp is not None:
                fbo_id, w, h = pp.front.id, pp.width, pp.height
            elif which.startswith("layer:") and which[6:] in self._layer_fb:
                fb = self._layer_fb[which[6:]]
                fbo_id, w, h = fb.id, fb.width, fb.height
            elif which.startswith("clip:") and which[5:] in self._clips:
                gpu = self._clips[which[5:]]
                if gpu.pp is None:
                    return None
                fbo_id, (w, h) = gpu.pp.front.id, (gpu.pp.width, gpu.pp.height)
            if fbo_id is None:
                return None
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, fbo_id)
            GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
            data = GL.glReadPixels(0, 0, w, h, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
            arr = np.frombuffer(data, np.uint8).reshape(h, w, 4)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
            return arr.copy()
        finally:
            self._ctx.doneCurrent()
