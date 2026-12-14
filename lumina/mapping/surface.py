"""Mapping surface: a masked, perspective-warped projection area.

Each surface has
  * `points`: the mask polygon (any number of vertices, concave allowed)
  * `warp`:   4 corners (TL, TR, BR, BL) the content's unit square is mapped to
              through a homography. For rectangles/quads the warp is linked to
              the points (classic corner pinning). For ellipses and free
              polygons it starts as the bounding box and can be edited
              separately to add perspective.
  * a content source: the whole composition or a single layer (with all of the
    layer's playback, effects, opacity...).
"""

from __future__ import annotations

import numpy as np

from lumina.core.enums import BLEND_MODES, FIT_MODES, STRETCH
from lumina.core.ids import new_id
from lumina.mapping import geometry as geo

RECT = "rect"
ELLIPSE = "ellipse"
POLYGON = "polygon"
COMPOSITION = "composition"


class Surface:
    def __init__(self, name: str, kind: str, points, warp=None, uid: str | None = None):
        self.uid = uid or new_id()
        self.name = name
        self.kind = kind
        self.points = np.asarray(points, float).reshape(-1, 2)
        self.warp_linked = kind == RECT and len(self.points) == 4
        self.warp = np.asarray(warp, float).reshape(4, 2) if warp is not None else self._bbox_quad()
        if self.warp_linked:
            self.warp = self.points.copy()
        self.source: str = COMPOSITION      # "composition" or a layer uid
        self.fit_mode: str = STRETCH
        self.opacity: float = 1.0
        self.blend_mode: str = "Normal"
        self.enabled: bool = True

    # --- constructors ------------------------------------------------------
    @classmethod
    def rectangle(cls, name, x0, y0, x1, y1) -> "Surface":
        return cls(name, RECT, geo.rect_points(x0, y0, x1, y1))

    @classmethod
    def ellipse(cls, name, cx, cy, rx, ry, segments: int = 64) -> "Surface":
        return cls(name, ELLIPSE, geo.ellipse_points(cx, cy, rx, ry, segments))

    @classmethod
    def polygon(cls, name, points) -> "Surface":
        return cls(name, POLYGON, points)

    # --- geometry -----------------------------------------------------------
    def _bbox_quad(self) -> np.ndarray:
        x0, y0, x1, y1 = geo.bounds(self.points)
        return geo.rect_points(x0, y0, x1, y1)

    def center(self) -> np.ndarray:
        return geo.centroid(self.points)

    def _sync_warp(self) -> None:
        if self.warp_linked:
            self.warp = self.points.copy()

    def translate(self, dx: float, dy: float) -> None:
        d = np.array([dx, dy])
        self.points = self.points + d
        self.warp = self.warp + d

    def rotate(self, angle: float, canvas, center=None) -> None:
        c = self.center() if center is None else np.asarray(center, float)
        self.points = geo.rotate(self.points, angle, c, canvas)
        self.warp = geo.rotate(self.warp, angle, c, canvas)

    def scale(self, sx: float, sy: float, origin) -> None:
        o = np.asarray(origin, float)
        self.points = geo.scale(self.points, sx, sy, o)
        self.warp = geo.scale(self.warp, sx, sy, o)

    def move_vertex(self, index: int, pos) -> None:
        self.points[index] = pos
        if self.kind == ELLIPSE:
            self.kind = POLYGON  # an edited ellipse is a free shape from now on
        self._sync_warp()

    def insert_vertex(self, index: int, pos) -> None:
        self.points = np.insert(self.points, index, pos, axis=0)
        if self.warp_linked:
            self.warp_linked = False  # keep the current quad as warp
        if self.kind != POLYGON:
            self.kind = POLYGON

    def remove_vertex(self, index: int) -> bool:
        if len(self.points) <= 3:
            return False
        self.points = np.delete(self.points, index, axis=0)
        if self.warp_linked:
            self.warp_linked = False
        self.kind = POLYGON
        return True

    def move_warp_corner(self, index: int, pos) -> None:
        self.warp[index] = pos
        if self.warp_linked:
            self.points = self.warp.copy()

    def reset_warp(self) -> None:
        if self.warp_linked:
            return
        self.warp = self._bbox_quad()

    def inverse_warp(self) -> np.ndarray | None:
        return geo.quad_to_unit(self.warp)

    def contains(self, pt) -> bool:
        return geo.point_in_polygon(pt, self.points)

    # --- copy / persistence ------------------------------------------------
    def copy(self, name: str | None = None, keep_uid: bool = False) -> "Surface":
        s = Surface.from_dict(self.to_dict())
        if not keep_uid:
            s.uid = new_id()
        if name:
            s.name = name
        return s

    def to_dict(self) -> dict:
        return {
            "uid": self.uid, "name": self.name, "kind": self.kind,
            "points": self.points.round(6).tolist(), "warp": self.warp.round(6).tolist(),
            "warp_linked": self.warp_linked, "source": self.source, "fit_mode": self.fit_mode,
            "opacity": self.opacity, "blend_mode": self.blend_mode, "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Surface":
        s = cls(d.get("name", "Surface"), d.get("kind", POLYGON), d["points"], d.get("warp"), d.get("uid"))
        s.warp_linked = bool(d.get("warp_linked", s.warp_linked))
        if s.warp_linked and len(s.points) == 4:
            s.warp = s.points.copy()
        s.source = d.get("source", COMPOSITION)
        s.fit_mode = d.get("fit_mode", STRETCH) if d.get("fit_mode") in FIT_MODES else STRETCH
        s.opacity = float(d.get("opacity", 1.0))
        s.blend_mode = d.get("blend_mode", "Normal") if d.get("blend_mode") in BLEND_MODES else "Normal"
        s.enabled = bool(d.get("enabled", True))
        return s
