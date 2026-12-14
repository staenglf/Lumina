"""2D transform of a clip inside the composition (position, scale, rotation, anchor).

Coordinates
-----------
* position (pos_x, pos_y): offset of the clip from the composition centre, as a
  fraction of the composition size (1.0 = one full width/height). The UI shows
  pixels by multiplying with the composition size.
* scale_x / scale_y: per-axis scale (1.0 = 100 %), multiplied by the uniform
  `scale`.
* rotation: degrees, clockwise on screen.
* anchor (anchor_x, anchor_y): pivot for rotation/scale as a fraction of the
  clip's displayed size, relative to its centre (0, 0 = centre, -0.5/-0.5 = top
  left). Moving the anchor does not move the picture.

The renderer needs the *inverse* mapping (composition UV -> source UV) as a
3x3 matrix; `inverse_uv_matrix()` computes it, including the fit mode.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields

import numpy as np

from lumina.core.enums import FILL, FIT, STRETCH
from lumina.core.params import FloatParam, ParamSpec

TRANSFORM_PARAMS: tuple[ParamSpec, ...] = (
    FloatParam("pos_x", "Position X", 0.0, -2.0, 2.0, 0.001),
    FloatParam("pos_y", "Position Y", 0.0, -2.0, 2.0, 0.001),
    FloatParam("scale", "Scale", 1.0, 0.0, 8.0, 0.01),
    FloatParam("scale_x", "Scale X", 1.0, 0.0, 8.0, 0.01),
    FloatParam("scale_y", "Scale Y", 1.0, 0.0, 8.0, 0.01),
    FloatParam("rotation", "Rotation", 0.0, -360.0, 360.0, 0.1, "°"),
    FloatParam("anchor_x", "Anchor X", 0.0, -1.0, 1.0, 0.001),
    FloatParam("anchor_y", "Anchor Y", 0.0, -1.0, 1.0, 0.001),
)
TRANSFORM_SPECS = {p.name: p for p in TRANSFORM_PARAMS}


@dataclass
class Transform:
    pos_x: float = 0.0
    pos_y: float = 0.0
    scale: float = 1.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation: float = 0.0
    anchor_x: float = 0.0
    anchor_y: float = 0.0

    NAMES = ("pos_x", "pos_y", "scale", "scale_x", "scale_y", "rotation", "anchor_x", "anchor_y")

    def set(self, name: str, value) -> float:
        spec = TRANSFORM_SPECS.get(name)
        if spec is None:
            raise AttributeError(f"Transform has no parameter '{name}'")
        value = spec.coerce(value)
        setattr(self, name, value)
        return value

    def values(self) -> dict[str, float]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def is_identity(self) -> bool:
        return self == Transform()

    def reset(self) -> None:
        for f in fields(self):
            setattr(self, f.name, TRANSFORM_SPECS[f.name].default)

    def copy(self) -> "Transform":
        return Transform(**self.values())

    def to_dict(self) -> dict:
        return {k: round(v, 6) for k, v in self.values().items()}

    @classmethod
    def from_dict(cls, data: dict | None) -> "Transform":
        t = cls()
        for k, v in (data or {}).items():
            if k in TRANSFORM_SPECS:
                t.set(k, v)
        return t


def content_size(src_w: float, src_h: float, dst_w: float, dst_h: float, mode: str) -> tuple[float, float]:
    """Displayed size (px) of a source inside a container for the fit modes."""
    if src_w <= 0 or src_h <= 0 or mode == STRETCH:
        return float(dst_w), float(dst_h)
    kx, ky = dst_w / src_w, dst_h / src_h
    k = min(kx, ky) if mode == FIT else max(kx, ky) if mode == FILL else min(kx, ky)
    return src_w * k, src_h * k


def forward_matrix(values: dict, src_size: tuple[float, float], comp_size: tuple[float, float],
                   fit_mode: str) -> np.ndarray:
    """Source UV (0..1) -> composition pixels (y down)."""
    W, H = comp_size
    cw, ch = content_size(src_size[0], src_size[1], W, H, fit_mode)
    s = values.get("scale", 1.0)
    sx, sy = s * values.get("scale_x", 1.0), s * values.get("scale_y", 1.0)
    a = math.radians(values.get("rotation", 0.0))
    ax, ay = values.get("anchor_x", 0.0) * cw, values.get("anchor_y", 0.0) * ch
    px, py = values.get("pos_x", 0.0) * W, values.get("pos_y", 0.0) * H
    # uv -> local px (centred)
    to_local = np.array([[cw, 0, -cw / 2], [0, ch, -ch / 2], [0, 0, 1]], float)
    to_anchor = np.array([[1, 0, -ax], [0, 1, -ay], [0, 0, 1]], float)
    scale = np.diag([sx, sy, 1.0])
    c, si = math.cos(a), math.sin(a)
    rot = np.array([[c, -si, 0], [si, c, 0], [0, 0, 1]], float)
    place = np.array([[1, 0, W / 2 + px + ax], [0, 1, H / 2 + py + ay], [0, 0, 1]], float)
    return place @ rot @ scale @ to_anchor @ to_local


def inverse_uv_matrix(values: dict, src_size: tuple[float, float], comp_size: tuple[float, float],
                      fit_mode: str) -> np.ndarray | None:
    """Composition UV (0..1) -> source UV, or None if the transform is degenerate (scale 0)."""
    W, H = comp_size
    fwd = forward_matrix(values, src_size, comp_size, fit_mode)
    if abs(np.linalg.det(fwd[:2, :2])) < 1e-9:
        return None
    comp_uv_to_px = np.diag([float(W), float(H), 1.0])
    return np.linalg.inv(fwd) @ comp_uv_to_px


def clip_corners(values: dict, src_size, comp_size, fit_mode) -> np.ndarray:
    """The four corners (TL, TR, BR, BL) of the displayed clip in composition pixels."""
    fwd = forward_matrix(values, src_size, comp_size, fit_mode)
    pts = np.array([[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float).T
    out = fwd @ pts
    return (out[:2] / out[2]).T
