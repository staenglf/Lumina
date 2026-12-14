"""Loaders for effect resource files (FILE parameters), e.g. 3D LUTs.

A loader turns a file into an RGBA uint8 image (uploaded as a 2D texture) and
an `info` vec4 passed to the shader as `p_<name>_info`. Loaders run on the
GUI thread when the file changes; results are cached by the renderer.

Register new loaders with `register_loader(name, fn)`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np

Loader = Callable[[str], tuple[np.ndarray, tuple[float, float, float, float]]]
_LOADERS: dict[str, Loader] = {}


def register_loader(name: str, fn: Loader) -> None:
    _LOADERS[name] = fn


def get_loader(name: str) -> Loader | None:
    return _LOADERS.get(name)


def load_cube_lut(path: str) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """Adobe/Resolve .cube 3D LUT -> 2D strip (width N*N, height N): x = r + b*N, y = g."""
    size = 0
    dmin, dmax = np.zeros(3), np.ones(3)
    rows: list[list[float]] = []
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key = line.split()[0].upper()
        if key == "LUT_3D_SIZE":
            size = int(line.split()[1])
        elif key == "LUT_1D_SIZE":
            raise ValueError("1D LUTs are not supported (use a 3D .cube LUT)")
        elif key == "DOMAIN_MIN":
            dmin = np.array([float(v) for v in line.split()[1:4]])
        elif key == "DOMAIN_MAX":
            dmax = np.array([float(v) for v in line.split()[1:4]])
        elif key == "TITLE" or key.isalpha() or key.startswith("LUT_"):
            continue
        else:
            parts = line.split()
            if len(parts) >= 3:
                rows.append([float(parts[0]), float(parts[1]), float(parts[2])])
    if size < 2 or len(rows) != size ** 3:
        raise ValueError(f"Invalid .cube LUT (size {size}, {len(rows)} entries)")
    data = (np.asarray(rows, np.float64) - dmin) / np.maximum(dmax - dmin, 1e-9)
    # .cube order: r changes fastest, then g, then b -> index [b, g, r]
    cube = data.reshape(size, size, size, 3)
    strip = np.zeros((size, size * size, 4), np.uint8)
    for b in range(size):
        strip[:, b * size:(b + 1) * size, :3] = np.clip(cube[b] * 255 + 0.5, 0, 255).astype(np.uint8)
    strip[..., 3] = 255
    return strip, (float(size), 0.0, 0.0, 0.0)


register_loader("cube_lut", load_cube_lut)
