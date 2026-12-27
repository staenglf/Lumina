"""Thin OpenGL 3.3 core helpers (programs, textures, framebuffers) on top of PyOpenGL."""

from __future__ import annotations

import logging
import os

import OpenGL

# Per-call error checking costs a glGetError round-trip on every GL call.
OpenGL.ERROR_CHECKING = os.environ.get("LUMINA_GL_DEBUG") == "1"
OpenGL.ERROR_LOGGING = False

import numpy as np  # noqa: E402
from OpenGL import GL  # noqa: E402,F401  (re-exported)

log = logging.getLogger(__name__)


class ShaderError(RuntimeError):
    pass


def _compile(src: str, stype) -> int:
    sh = GL.glCreateShader(stype)
    GL.glShaderSource(sh, src)
    GL.glCompileShader(sh)
    if not GL.glGetShaderiv(sh, GL.GL_COMPILE_STATUS):
        info = GL.glGetShaderInfoLog(sh)
        GL.glDeleteShader(sh)
        raise ShaderError(info.decode(errors="replace") if isinstance(info, bytes) else str(info))
    return sh


class Program:
    def __init__(self, vertex_src: str, fragment_src: str):
        vs = _compile(vertex_src, GL.GL_VERTEX_SHADER)
        try:
            fs = _compile(fragment_src, GL.GL_FRAGMENT_SHADER)
        except ShaderError:
            GL.glDeleteShader(vs)
            raise
        self.id = GL.glCreateProgram()
        GL.glAttachShader(self.id, vs)
        GL.glAttachShader(self.id, fs)
        GL.glLinkProgram(self.id)
        GL.glDeleteShader(vs)
        GL.glDeleteShader(fs)
        if not GL.glGetProgramiv(self.id, GL.GL_LINK_STATUS):
            info = GL.glGetProgramInfoLog(self.id)
            GL.glDeleteProgram(self.id)
            raise ShaderError(info.decode(errors="replace") if isinstance(info, bytes) else str(info))
        self._locs: dict[str, int] = {}

    def use(self) -> None:
        GL.glUseProgram(self.id)

    def loc(self, name: str) -> int:
        loc = self._locs.get(name)
        if loc is None:
            loc = GL.glGetUniformLocation(self.id, name)
            self._locs[name] = loc
        return loc

    def set_int(self, name: str, v: int) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniform1i(loc, int(v))

    def set_float(self, name: str, v: float) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniform1f(loc, float(v))

    def set_vec2(self, name: str, x: float, y: float) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniform2f(loc, float(x), float(y))

    def set_vec3(self, name: str, x: float, y: float, z: float) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniform3f(loc, float(x), float(y), float(z))

    def set_vec4(self, name: str, x, y, z, w) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniform4f(loc, float(x), float(y), float(z), float(w))

    def set_mat3(self, name: str, m: np.ndarray) -> None:
        loc = self.loc(name)
        if loc >= 0:
            GL.glUniformMatrix3fv(loc, 1, GL.GL_TRUE, np.ascontiguousarray(m, dtype=np.float32))

    def delete(self) -> None:
        if self.id:
            GL.glDeleteProgram(self.id)
            self.id = 0


# live GL objects (leak diagnosis: status bar tooltip, soak test)
LIVE = {"textures": 0, "framebuffers": 0}
# LUMINA_GL_TRACK=1: remember where every live texture was created (leak hunting; costs a stack walk)
TRACK = os.environ.get("LUMINA_GL_TRACK", "") not in ("", "0")
ORIGINS: dict[int, str] = {}


def live_texture_origins(top: int = 10) -> list[tuple[int, str]]:
    """(count, creation stack) of the live textures, most frequent first (needs LUMINA_GL_TRACK=1)."""
    from collections import Counter
    return [(n, origin) for origin, n in Counter(ORIGINS.values()).most_common(top)]


class Texture:
    def __init__(self, width: int, height: int, internal=GL.GL_RGBA8, fmt=GL.GL_RGBA, linear: bool = True):
        self.width, self.height = int(width), int(height)
        self.internal, self.fmt = internal, fmt
        self.id = int(GL.glGenTextures(1))
        LIVE["textures"] += 1
        if TRACK:
            import traceback
            ORIGINS[self.id] = "".join(traceback.format_stack(limit=7)[:-1])
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, internal, self.width, self.height, 0, fmt, GL.GL_UNSIGNED_BYTE, None)
        filt = GL.GL_LINEAR if linear else GL.GL_NEAREST
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, filt)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, filt)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
        GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)

    def upload(self, data: np.ndarray, row_length: int = 0) -> None:
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, int(row_length))
        GL.glTexSubImage2D(GL.GL_TEXTURE_2D, 0, 0, 0, self.width, self.height, self.fmt, GL.GL_UNSIGNED_BYTE, data)
        GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, 0)

    def upload_from_pbo(self, offset: int, row_length: int = 0) -> None:
        """glTexSubImage2D from the bound GL_PIXEL_UNPACK_BUFFER at byte `offset` (asynchronous)."""
        import ctypes
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, int(row_length))
        GL.glTexSubImage2D(GL.GL_TEXTURE_2D, 0, 0, 0, self.width, self.height, self.fmt, GL.GL_UNSIGNED_BYTE,
                           ctypes.c_void_p(int(offset)))
        GL.glPixelStorei(GL.GL_UNPACK_ROW_LENGTH, 0)

    def bind(self, unit: int = 0) -> None:
        GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.id)

    def delete(self) -> None:
        if self.id:
            GL.glDeleteTextures([self.id])
            ORIGINS.pop(self.id, None)
            self.id = 0
            LIVE["textures"] -= 1


class Framebuffer:
    def __init__(self, width: int, height: int, stencil: bool = False, internal=GL.GL_RGBA8, linear: bool = True):
        self.width, self.height = int(width), int(height)
        self.texture = Texture(width, height, internal, GL.GL_RGBA, linear)
        self.id = int(GL.glGenFramebuffers(1))
        LIVE["framebuffers"] += 1
        self.rbo = 0
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.id)
        GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, self.texture.id, 0)
        if stencil:
            self.rbo = int(GL.glGenRenderbuffers(1))
            GL.glBindRenderbuffer(GL.GL_RENDERBUFFER, self.rbo)
            GL.glRenderbufferStorage(GL.GL_RENDERBUFFER, GL.GL_DEPTH24_STENCIL8, self.width, self.height)
            GL.glFramebufferRenderbuffer(GL.GL_FRAMEBUFFER, GL.GL_DEPTH_STENCIL_ATTACHMENT, GL.GL_RENDERBUFFER, self.rbo)
        status = GL.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER)
        if status != GL.GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError(f"Framebuffer incomplete: 0x{int(status):x}")

    def bind(self) -> None:
        GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.id)
        GL.glViewport(0, 0, self.width, self.height)

    def delete(self) -> None:
        self.texture.delete()
        if self.rbo:
            GL.glDeleteRenderbuffers(1, [self.rbo])
            self.rbo = 0
        if self.id:
            GL.glDeleteFramebuffers(1, [self.id])
            self.id = 0
            LIVE["framebuffers"] -= 1


class PingPong:
    """Two framebuffers of equal size; render from `front` into `back`, then swap()."""

    def __init__(self, width: int, height: int, stencil: bool = False):
        self.width, self.height, self.stencil = width, height, stencil
        self.front = Framebuffer(width, height, stencil)
        self.back = Framebuffer(width, height, stencil)

    def matches(self, width: int, height: int) -> bool:
        return self.width == width and self.height == height

    def swap(self) -> None:
        self.front, self.back = self.back, self.front

    def copy_front_to_back(self) -> None:
        GL.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, self.front.id)
        GL.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, self.back.id)
        GL.glBlitFramebuffer(0, 0, self.width, self.height, 0, 0, self.width, self.height,
                             GL.GL_COLOR_BUFFER_BIT, GL.GL_NEAREST)

    def delete(self) -> None:
        self.front.delete()
        self.back.delete()


def ensure_pingpong(pp: PingPong | None, width: int, height: int, stencil: bool = False) -> PingPong:
    if pp is not None and pp.matches(width, height):
        return pp
    if pp is not None:
        pp.delete()
    return PingPong(width, height, stencil)
