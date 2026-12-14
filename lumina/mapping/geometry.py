"""Geometry helpers for mapping: homographies, shapes and transforms.

Coordinates are normalized output-canvas coordinates: (0,0) top-left,
(1,1) bottom-right. Operations that depend on the physical aspect ratio
(rotation, circles) receive the canvas size explicitly.
"""

from __future__ import annotations

import math

import numpy as np

UNIT_SQUARE = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])


def homography(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """3x3 matrix H with dst ~ H * src for four point correspondences."""
    a, b = [], []
    for (x, y), (u, v) in zip(np.asarray(src, float), np.asarray(dst, float)):
        a.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.append(u)
        a.append([0, 0, 0, x, y, 1, -v * x, -v * y]); b.append(v)
    h = np.linalg.solve(np.array(a), np.array(b))
    return np.append(h, 1.0).reshape(3, 3)


def apply_homography(h: np.ndarray, pts: np.ndarray) -> np.ndarray:
    pts = np.asarray(pts, float)
    p = np.c_[pts, np.ones(len(pts))] @ h.T
    return p[:, :2] / p[:, 2:3]


def quad_to_unit(quad: np.ndarray) -> np.ndarray | None:
    """Inverse warp: maps canvas positions inside `quad` to unit-square UVs. None if degenerate."""
    try:
        h = homography(UNIT_SQUARE, quad)
        return np.linalg.inv(h)
    except np.linalg.LinAlgError:
        return None


def quad_pixel_size(quad: np.ndarray, canvas: tuple[int, int]) -> tuple[float, float]:
    """Approximate width/height of a warp quad in canvas pixels (for fit/fill)."""
    q = np.asarray(quad, float) * np.array(canvas, float)
    w = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    h = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    return float(w), float(h)


def rect_points(x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    xa, xb = sorted((x0, x1))
    ya, yb = sorted((y0, y1))
    return np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]], float)


def ellipse_points(cx: float, cy: float, rx: float, ry: float, segments: int = 64) -> np.ndarray:
    t = np.linspace(0, 2 * math.pi, segments, endpoint=False)
    return np.c_[cx + rx * np.cos(t), cy + ry * np.sin(t)]


def bounds(pts: np.ndarray) -> tuple[float, float, float, float]:
    pts = np.asarray(pts, float)
    return float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max())


def centroid(pts: np.ndarray) -> np.ndarray:
    x0, y0, x1, y1 = bounds(pts)
    return np.array([(x0 + x1) / 2, (y0 + y1) / 2])


def rotate(pts: np.ndarray, angle: float, center, canvas: tuple[int, int]) -> np.ndarray:
    """Rotate normalized points by `angle` radians around `center`, preserving pixel aspect."""
    scale = np.array(canvas, float)
    p = (np.asarray(pts, float) - center) * scale
    c, s = math.cos(angle), math.sin(angle)
    r = p @ np.array([[c, s], [-s, c]])
    return r / scale + center


def scale(pts: np.ndarray, sx: float, sy: float, origin) -> np.ndarray:
    return (np.asarray(pts, float) - origin) * np.array([sx, sy]) + origin


def point_in_polygon(pt, poly: np.ndarray) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def distance_to_segment(p, a, b) -> float:
    p, a, b = (np.asarray(v, float) for v in (p, a, b))
    ab = b - a
    t = 0.0 if not ab.any() else float(np.clip(np.dot(p - a, ab) / np.dot(ab, ab), 0, 1))
    return float(np.linalg.norm(p - (a + t * ab)))
