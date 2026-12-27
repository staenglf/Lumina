"""Decoded frame container handed from decoder threads to the render engine.

Frames are kept in their native planar YUV layout whenever possible; the color
conversion happens on the GPU (see render/shaders.py CONVERT_FS). This avoids an
expensive CPU swscale pass per frame and per layer.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

import numpy as np

YUV420 = "yuv420p"
RGBA = "rgba"
BGRA = "bgra"       # uploaded with GL_BGRA (camera / NDI)
RGBX = "rgbx"       # like RGBA but the alpha byte is ignored (opaque)
BGRX = "bgrx"
GRAY = "gray8"       # one 8-bit plane: masks (lumina/ai/matting.py), never a picture of its own
NV12 = "nv12"       # Y plane + interleaved UV plane (most webcams / capture cards)

_serials = itertools.count(1)


def next_serial() -> int:
    return next(_serials)


@dataclass
class FrameData:
    fmt: str                      # YUV420, NV12, RGBA, BGRA, RGBX, BGRX
    width: int
    height: int
    planes: list[np.ndarray]      # YUV: 3 arrays (rows, linesize); RGBA: 1 array (h, w, 4)
    row_lengths: list[int]        # pixels per stored row for each plane (GL_UNPACK_ROW_LENGTH)
    pts: float = 0.0              # timeline position in seconds
    full_range: bool = False
    bt709: bool = True
    serial: int = 0
    owner: object = None          # keeps zero-copy plane memory alive (e.g. the PyAV frame)
    # cross-fade (folder player): this frame is drawn with weight `mix` over `mix_from` (aspect-fit, on the GPU)
    mix_from: "FrameData | None" = None
    mix: float = 1.0

    @staticmethod
    def from_rgba(arr: np.ndarray, pts: float = 0.0) -> "FrameData":
        arr = np.ascontiguousarray(arr, dtype=np.uint8)
        h, w = arr.shape[:2]
        return FrameData(RGBA, w, h, [arr], [w], pts=pts, full_range=True, serial=next_serial())


ALPHA_FORMAT_PREFIXES = ("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya8", "ya16", "pal8", "rgba64", "bgra64")


def frame_from_av(frame, pts: float) -> FrameData:
    """Convert a PyAV VideoFrame into FrameData, copying plane memory."""
    name = frame.format.name
    if name.startswith(ALPHA_FORMAT_PREFIXES):
        arr = frame.to_ndarray(format="rgba")
        data = FrameData.from_rgba(arr, pts)
        return data
    if name not in ("yuv420p", "yuvj420p"):
        frame = frame.reformat(format="yuv420p")
    w, h = frame.width, frame.height
    heights = (h, (h + 1) // 2, (h + 1) // 2)
    planes, rows = [], []
    for plane, ph in zip(frame.planes, heights):
        ls = plane.line_size
        # zero copy: FFmpeg frame buffers are reference counted; FrameData.owner keeps the frame alive
        buf = np.frombuffer(plane, dtype=np.uint8, count=ls * ph)
        planes.append(buf.reshape(ph, ls))
        rows.append(ls)
    full = name == "yuvj420p" or int(getattr(frame, "color_range", 0) or 0) == 2
    cs = int(getattr(frame, "colorspace", 2) or 2)
    if cs == 1:
        bt709 = True
    elif cs in (5, 6):
        bt709 = False
    else:
        bt709 = h >= 720 or w >= 1280
    return FrameData(YUV420, w, h, planes, rows, pts=pts, full_range=full, bt709=bt709, serial=next_serial(),
                     owner=frame)
