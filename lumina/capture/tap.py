"""FrameTap: subscription to rendered frames of the engine (recording, NDI output).

A tap names a texture of the render pipeline and the size/rate it wants. The
RenderEngine scales the texture on the GPU, reads it back asynchronously
through pixel-buffer objects (no pipeline stall) and calls `callback(frame, t)`
on the GUI thread with a HxWx4 uint8 array (RGBA, or BGRA if `bgra`), rows top
to bottom, and the capture time `t` (perf_counter). Consumers should hand the
array to their own worker thread quickly.

Sources: "output" (mapped projector output), "composition" (final mix),
"layer:<uid>" (one layer canvas).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from lumina.core.ids import new_id


@dataclass(eq=False)
class FrameTap:
    source: str
    callback: Callable[[np.ndarray, float], None]
    width: int = 0              # 0 = size of the source texture
    height: int = 0
    fps: float = 30.0
    bgra: bool = False
    opaque: bool = True         # premultiply onto black and force alpha = 1
    nv12: bool = False          # convert on the GPU (BT.709 limited range); callback gets (h*3/2, w) uint8
    uid: str = field(default_factory=new_id)
    # runtime (managed by the engine)
    next_due: float = 0.0
    dropped: int = 0
