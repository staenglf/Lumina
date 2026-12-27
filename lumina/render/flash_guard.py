"""Flash guard: limits rapid brightness changes of the finished picture to N flashes per second.

Photosensitivity safety for everything that reaches the audience - not only the Strobe effect, also LFO /
beat modulated opacity, flicker effects, fast clip launches or flashing video content.

Model (after WCAG 2.x "three flashes"): the relative (linear) luminance of five regions - the whole frame
and its four quarters (each 25 % of the area) - is tracked. A *transition* is a luminance swing of at
least THRESHOLD from the last extreme, in the opposite direction of the previous transition, where the
darker value is below 0.8. Two transitions are one flash. If a region already had 2 x N transitions within
the last second, the next swing is damped: the displayed picture is mixed with the previously displayed
picture just enough that the region's luminance stays inside the threshold band. It follows the content
again as soon as the 1 s window has room.

Everything runs on the GPU (no read-back stall): luminance -> 256x256 texture + mipmaps (levels 7/8 are the
quarters / the whole frame), a 15x1 float state texture (per region: extreme, direction, displayed
luminance, the last 6 transition times) updated by one shader, then a full-size mix pass. A small
asynchronous PBO read-back of the state feeds the UI indicator and the tests (one frame late, no stall).
"""

from __future__ import annotations

import ctypes
import logging

import numpy as np

from lumina.render.gl import GL, Framebuffer, Program

log = logging.getLogger(__name__)

THRESHOLD = 0.1          # relative luminance change of a transition (WCAG general flash threshold)
REGIONS = 5
MAX_TRANSITIONS = 6      # stored transition times per region (= 3 flashes)
WINDOW_S = 1.1           # "per second" with a safety margin against frame timing jitter
LUM_SIZE = 256

QUAD_VS = """#version 330 core
out vec2 v_uv;
const vec2 P[4] = vec2[4](vec2(0.0, 0.0), vec2(1.0, 0.0), vec2(0.0, 1.0), vec2(1.0, 1.0));
void main() { v_uv = P[gl_VertexID]; gl_Position = vec4(v_uv * 2.0 - 1.0, 0.0, 1.0); }
"""

LUM_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_tex;
void main() {
    vec4 c = texture(u_tex, v_uv);
    vec3 lin = pow(clamp(c.rgb * c.a, 0.0, 1.0), vec3(2.2));       // displayed over black
    fragColor = vec4(dot(lin, vec3(0.2126, 0.7152, 0.0722)), 0.0, 0.0, 1.0);
}
"""

STATE_FS = """#version 330 core
out vec4 fragColor;
uniform sampler2D u_prev;     // 15x1 state of the last frame
uniform sampler2D u_lum;      // luminance with mipmaps
uniform float u_now;
uniform int u_max;            // allowed transitions per second (2 x flashes)
uniform float u_thr;
uniform float u_window;

float region_lum(int r) {
    if (r == 0) return texelFetch(u_lum, ivec2(0, 0), 8).r;
    int q = r - 1;
    return texelFetch(u_lum, ivec2(q % 2, q / 2), 7).r;
}

bool is_transition(float e, float dir, float d) {
    if (min(e, d) >= 0.8) return false;
    if (dir > 0.5) return d <= e - u_thr;
    if (dir < -0.5) return d >= e + u_thr;
    return abs(d - e) >= u_thr;
}

void load(int r, out float e, out float dir, out float dp, out float ts[6], out bool init) {
    vec4 s0 = texelFetch(u_prev, ivec2(r * 3, 0), 0);
    vec4 s1 = texelFetch(u_prev, ivec2(r * 3 + 1, 0), 0);
    vec4 s2 = texelFetch(u_prev, ivec2(r * 3 + 2, 0), 0);
    init = s2.w < 0.5;
    float i = region_lum(r);
    e = init ? i : s0.x;
    dir = init ? 0.0 : s0.y;
    dp = init ? i : s0.z;
    ts[0] = s1.x; ts[1] = s1.y; ts[2] = s1.z; ts[3] = s1.w; ts[4] = s2.x; ts[5] = s2.y;
    if (init) for (int k = 0; k < 6; k++) ts[k] = -1.0e9;
}

float region_k(int r) {
    float e, dir, dp, ts[6]; bool init;
    load(r, e, dir, dp, ts, init);
    float i = region_lum(r);
    int count = 0;
    for (int k = 0; k < 6; k++) if (ts[k] > u_now - u_window) count++;
    if (count < u_max || !is_transition(e, dir, i)) return 1.0;
    float band = 0.9 * u_thr;
    float d;
    if (dir > 0.5) d = max(i, e - band);
    else if (dir < -0.5) d = min(i, e + band);
    else d = clamp(i, e - band, e + band);
    if (abs(i - dp) < 1.0e-5) return 1.0;
    return clamp((d - dp) / (i - dp), 0.0, 1.0);
}

void main() {
    int x = int(gl_FragCoord.x);
    int r = x / 3;
    int part = x - r * 3;
    float kmin = 1.0;
    for (int q = 0; q < 5; q++) kmin = min(kmin, region_k(q));
    float e, dir, dp, ts[6]; bool init;
    load(r, e, dir, dp, ts, init);
    float i = region_lum(r);
    float d = dp + kmin * (i - dp);
    if (is_transition(e, dir, d)) {
        for (int k = 5; k > 0; k--) ts[k] = ts[k - 1];
        ts[0] = u_now;
        dir = d > e ? 1.0 : -1.0;
        e = d;
    } else if ((dir > 0.5 && d > e) || (dir < -0.5 && d < e)) {
        e = d;                                   // follow the extreme
    }
    if (part == 0) fragColor = vec4(e, dir, d, kmin);
    else if (part == 1) fragColor = vec4(ts[0], ts[1], ts[2], ts[3]);
    else fragColor = vec4(ts[4], ts[5], kmin, 1.0);
}
"""

MIX_FS = """#version 330 core
in vec2 v_uv;
out vec4 fragColor;
uniform sampler2D u_src;
uniform sampler2D u_last;
uniform sampler2D u_state;
void main() {
    float k = texelFetch(u_state, ivec2(2, 0), 0).z;
    vec4 cur = texture(u_src, v_uv);
    if (k >= 0.9999) { fragColor = cur; return; }
    // mix in linear light: then the region luminance is exactly the one the state pass planned
    vec4 last = texture(u_last, v_uv);
    vec3 lin = mix(pow(last.rgb, vec3(2.2)), pow(cur.rgb, vec3(2.2)), k);
    fragColor = vec4(pow(lin, vec3(1.0 / 2.2)), mix(last.a, cur.a, k));
}
"""


class _Shared:
    """Programs + VAO, shared by all guards of one context."""
    programs: dict | None = None

    @classmethod
    def get(cls) -> dict:
        if cls.programs is None:
            cls.programs = {"lum": Program(QUAD_VS, LUM_FS), "state": Program(QUAD_VS, STATE_FS),
                            "mix": Program(QUAD_VS, MIX_FS), "vao": int(GL.glGenVertexArrays(1))}
        return cls.programs

    @classmethod
    def release(cls) -> None:
        if cls.programs is not None:
            for key in ("lum", "state", "mix"):
                cls.programs[key].delete()
            GL.glDeleteVertexArrays(1, [cls.programs["vao"]])
            cls.programs = None


class FlashGuard:
    """One guard per picture (composition, output). All methods need the engine's GL context."""

    def __init__(self, name: str):
        self.name = name
        self._lum: Framebuffer | None = None
        self._state: list[Framebuffer] = []
        self._last: Framebuffer | None = None
        self._size = (0, 0)
        self._pbo = 0
        self._pbo_pending = False
        self._read_frame = 0
        self._frame = 0
        # last read-back (one frame late) for UI / tests
        self.damping = 1.0             # mix factor of the newest frame (1 = untouched)
        self.transitions = 0           # transitions in the last second (max over regions)
        self.limited_frames = 0        # frames that were damped since start
        self.last_now = 0.0

    @property
    def active(self) -> bool:
        return self.damping < 0.999

    def reset(self) -> None:
        self.delete()

    def delete(self) -> None:
        for fb in [self._lum, self._last] + self._state:
            if fb is not None:
                fb.delete()
        self._lum, self._last, self._state = None, None, []
        if self._pbo:
            GL.glDeleteBuffers(1, [self._pbo])
            self._pbo = 0
        self._pbo_pending = False
        self._size = (0, 0)
        self.damping, self.transitions = 1.0, 0

    def _ensure(self, w: int, h: int) -> None:
        if self._size == (w, h) and self._lum is not None:
            return
        self.delete()
        self._lum = Framebuffer(LUM_SIZE, LUM_SIZE, internal=GL.GL_R16F)
        tex = self._lum.texture
        tex.bind(0)
        GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_NEAREST_MIPMAP_NEAREST)
        self._state = [Framebuffer(REGIONS * 3, 1, internal=GL.GL_RGBA32F, linear=False) for _ in range(2)]
        for fb in self._state:                   # w = 0 marks "not initialised"
            fb.bind()
            GL.glClearColor(0.0, 0.0, 0.0, 0.0)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
        self._last = Framebuffer(w, h)
        self._size = (w, h)
        self._pbo = int(GL.glGenBuffers(1))
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, self._pbo)
        GL.glBufferData(GL.GL_PIXEL_PACK_BUFFER, REGIONS * 3 * 16, None, GL.GL_STREAM_READ)
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)

    def process(self, src: Framebuffer, dst: Framebuffer, now: float, flashes_per_second: float) -> None:
        """Write the limited picture of `src` into `dst` (same size). Leaves blending disabled."""
        w, h = src.width, src.height
        self._ensure(w, h)
        p = _Shared.get()
        GL.glDisable(GL.GL_BLEND)
        GL.glBindVertexArray(p["vao"])
        # 1) luminance + mipmaps
        self._lum.bind()
        p["lum"].use()
        src.texture.bind(0)
        p["lum"].set_int("u_tex", 0)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        self._lum.texture.bind(0)
        GL.glGenerateMipmap(GL.GL_TEXTURE_2D)
        # 2) state update
        prev, cur = self._state
        cur.bind()
        prog = p["state"]
        prog.use()
        prev.texture.bind(0)
        prog.set_int("u_prev", 0)
        self._lum.texture.bind(1)
        prog.set_int("u_lum", 1)
        prog.set_float("u_now", float(now))
        prog.set_int("u_max", int(max(1, min(MAX_TRANSITIONS, round(2 * flashes_per_second)))))
        prog.set_float("u_thr", THRESHOLD)
        prog.set_float("u_window", WINDOW_S)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        self._state = [cur, prev]
        # 3) mix with the last displayed picture
        dst.bind()
        prog = p["mix"]
        prog.use()
        src.texture.bind(0)
        prog.set_int("u_src", 0)
        self._last.texture.bind(1)
        prog.set_int("u_last", 1)
        cur.texture.bind(2)
        prog.set_int("u_state", 2)
        GL.glDrawArrays(GL.GL_TRIANGLE_STRIP, 0, 4)
        GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, dst.id)
        GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, self._last.id)
        GL.glBlitFramebuffer(0, 0, w, h, 0, 0, w, h, GL.GL_COLOR_BUFFER_BIT, GL.GL_NEAREST)
        self._frame += 1
        self._readback(cur, now)

    def _readback(self, state: Framebuffer, now: float) -> None:
        """Collect last frame's state (if queued) and queue this frame's: never waits for the GPU."""
        GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, self._pbo)
        try:
            if self._pbo_pending:
                ptr = GL.glMapBufferRange(GL.GL_PIXEL_PACK_BUFFER, 0, REGIONS * 3 * 16, GL.GL_MAP_READ_BIT)
                if ptr:
                    addr = ptr if isinstance(ptr, int) else ctypes.cast(ptr, ctypes.c_void_p).value
                    raw = (ctypes.c_float * (REGIONS * 12)).from_address(addr)
                    arr = np.frombuffer(raw, np.float32).reshape(REGIONS, 3, 4).copy()
                    GL.glUnmapBuffer(GL.GL_PIXEL_PACK_BUFFER)
                    self._apply_readback(arr)
                self._pbo_pending = False
            GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, state.id)
            GL.glReadPixels(0, 0, REGIONS * 3, 1, GL.GL_RGBA, GL.GL_FLOAT, ctypes.c_void_p(0))
            self._pbo_pending = True
            self.last_now = now
        finally:
            GL.glBindBuffer(GL.GL_PIXEL_PACK_BUFFER, 0)

    def _apply_readback(self, arr: np.ndarray) -> None:
        self.damping = float(arr[0, 2, 2])
        times = arr[:, 1:, :].reshape(REGIONS, 8)[:, :6]
        self.transitions = int(max((times > self.last_now - WINDOW_S).sum(axis=1)))
        if self.damping < 0.999:
            self.limited_frames += 1

    @staticmethod
    def release_shared() -> None:
        _Shared.release()
