"""Composition view with an on-screen transform gizmo for the selected clip.

Drag inside the clip to move it, drag a corner to scale uniformly, an edge
handle to scale one axis, the round handle to rotate (Shift snaps to 15°).
Arrow keys nudge by 1 px (Shift: 10 px). Edits go to the clip model only.
"""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen, QPolygonF

from lumina.clips.transform import clip_corners
from lumina.render.views import TextureView
from lumina.ui import theme

HANDLE = 5.0
ROT_DIST = 26.0


class ClipTransformView(TextureView):
    def __init__(self, services, provider, parent=None):
        super().__init__(services.engine, provider, parent)
        self.services = services
        self.session = services.session
        self.gizmo = True
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._drag: dict | None = None
        self._last_key = None
        deck = self.session.layers
        deck.selection_changed.connect(self.overlay.update)
        deck.grid_changed.connect(self.overlay.update)

    # --- geometry ------------------------------------------------------------------
    def clip(self):
        clip = self.session.layers.selected_clip
        if clip is None or not self.gizmo:
            return None
        return clip

    def _comp(self) -> tuple[float, float]:
        w, h = self.session.composition_size
        return float(w), float(h)

    def _src_size(self, clip) -> tuple[float, float]:
        size = self.services.engine.clip_source_size(clip.uid)
        if size:
            return float(size[0]), float(size[1])
        item = self.session.media.get(clip.media_id)
        if item and item.width and item.height:
            return float(item.width), float(item.height)
        return self._comp()

    def _to_widget(self, pts: np.ndarray) -> list[QPointF]:
        r = self.content_rect()
        W, H = self._comp()
        if r.isNull() or W <= 0:
            return []
        k = r.width() / W
        return [QPointF(r.x() + x * k, r.y() + y * k) for x, y in pts]

    def _to_comp(self, p: QPointF) -> np.ndarray:
        r = self.content_rect()
        W, _ = self._comp()
        k = W / max(r.width(), 1e-6)
        return np.array([(p.x() - r.x()) * k, (p.y() - r.y()) * k])

    def _geometry(self, clip):
        values = clip.transform.values()
        corners = clip_corners(values, self._src_size(clip), self._comp(), clip.fit_mode)
        W, H = self._comp()
        from lumina.clips.transform import content_size
        sw, sh = self._src_size(clip)
        cw, ch = content_size(sw, sh, W, H, clip.fit_mode)
        pivot = np.array([W / 2 + values["pos_x"] * W + values["anchor_x"] * cw,
                          H / 2 + values["pos_y"] * H + values["anchor_y"] * ch])
        return corners, pivot

    def _handles(self, clip):
        corners, pivot = self._geometry(clip)
        wc = self._to_widget(corners)
        if len(wc) != 4:
            return None
        edges = [QPointF((wc[i].x() + wc[(i + 1) % 4].x()) / 2, (wc[i].y() + wc[(i + 1) % 4].y()) / 2)
                 for i in range(4)]
        top = edges[0]
        center = QPointF(sum(p.x() for p in wc) / 4, sum(p.y() for p in wc) / 4)
        d = top - center
        n = math.hypot(d.x(), d.y()) or 1.0
        rot = QPointF(top.x() + d.x() / n * ROT_DIST, top.y() + d.y() / n * ROT_DIST)
        [wp] = self._to_widget(np.array([pivot]))
        return wc, edges, rot, wp

    # --- painting ------------------------------------------------------------------
    def _on_frame(self) -> None:
        super()._on_frame()
        clip = self.clip()
        key = None
        if clip is not None and self.isVisible():
            key = (tuple(clip.transform.values().values()), self._src_size(clip), tuple(self.content_rect().getRect()))
        if key != self._last_key:
            self._last_key = key
            self.overlay.update()

    def paint_overlay(self, p) -> None:
        clip = self.clip()
        if clip is None:
            return
        h = self._handles(clip)
        if h is None:
            return
        wc, edges, rot, pivot = h
        layer = self.session.layers.current
        live = layer is not None and clip in layer.live_clips()
        color = QColor(theme.ACCENT if live else theme.TEXT_DIM)
        pen = QPen(color, 1.2, Qt.PenStyle.SolidLine if live else Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(QPolygonF(wc))
        p.drawLine(edges[0], rot)
        p.setBrush(QColor(theme.BG0))
        for pt in wc + edges:
            p.drawRect(QRectF(pt.x() - HANDLE / 2 - 0.5, pt.y() - HANDLE / 2 - 0.5, HANDLE + 1, HANDLE + 1))
        p.setBrush(color)
        p.drawEllipse(rot, 4.5, 4.5)
        p.setPen(QPen(color, 1))
        p.drawLine(QPointF(pivot.x() - 6, pivot.y()), QPointF(pivot.x() + 6, pivot.y()))
        p.drawLine(QPointF(pivot.x(), pivot.y() - 6), QPointF(pivot.x(), pivot.y() + 6))

    # --- interaction ---------------------------------------------------------------
    def _hit(self, pos: QPointF):
        clip = self.clip()
        if clip is None:
            return None
        h = self._handles(clip)
        if h is None:
            return None
        wc, edges, rot, _ = h

        def near(a, b, r=HANDLE + 3):
            return abs(a.x() - b.x()) <= r and abs(a.y() - b.y()) <= r

        if near(pos, rot, 8):
            return ("rotate", None)
        for i, c in enumerate(wc):
            if near(pos, c):
                return ("scale", i)
        for i, e in enumerate(edges):
            if near(pos, e):
                return ("scale_y" if i % 2 == 0 else "scale_x", i)
        if QPolygonF(wc).containsPoint(pos, Qt.FillRule.OddEvenFill):
            return ("move", None)
        return None

    def mousePressEvent(self, e):
        hit = self._hit(e.position()) if e.button() == Qt.MouseButton.LeftButton else None
        if hit is None:
            return super().mousePressEvent(e)
        clip = self.clip()
        corners, pivot = self._geometry(clip)
        self._drag = {"kind": hit[0], "index": hit[1], "start": self._to_comp(e.position()),
                      "values": clip.transform.values(), "pivot": pivot, "corners": corners}

    def mouseMoveEvent(self, e):
        if self._drag is None:
            hit = self._hit(e.position())
            shape = {None: Qt.CursorShape.ArrowCursor, "move": Qt.CursorShape.SizeAllCursor,
                     "rotate": Qt.CursorShape.CrossCursor, "scale": Qt.CursorShape.SizeFDiagCursor,
                     "scale_x": Qt.CursorShape.SizeHorCursor, "scale_y": Qt.CursorShape.SizeVerCursor}
            self.setCursor(shape[hit[0] if hit else None])
            return
        clip = self.clip()
        if clip is None:
            self._drag = None
            return
        d = self._drag
        cur = self._to_comp(e.position())
        start, v0, pivot = d["start"], d["values"], d["pivot"]
        W, H = self._comp()
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        kind = d["kind"]
        if kind == "move":
            delta = cur - start
            if shift:                                   # axis lock
                delta[abs(delta[0]) < abs(delta[1])] = 0.0
            clip.set_transform("pos_x", v0["pos_x"] + delta[0] / W)
            clip.set_transform("pos_y", v0["pos_y"] + delta[1] / H)
        elif kind == "rotate":
            a0 = math.degrees(math.atan2(*(start - pivot)[::-1]))
            a1 = math.degrees(math.atan2(*(cur - pivot)[::-1]))
            rot = v0["rotation"] + (a1 - a0)
            rot = (rot + 180.0) % 360.0 - 180.0
            if shift:
                rot = round(rot / 15.0) * 15.0
            clip.set_transform("rotation", rot)
        elif kind == "scale":
            r0 = np.linalg.norm(start - pivot)
            r1 = np.linalg.norm(cur - pivot)
            if r0 > 1e-3:
                clip.set_transform("scale", max(0.01, v0["scale"] * r1 / r0))
        else:
            c = d["corners"]
            axis = (c[1] - c[0]) if kind == "scale_x" else (c[3] - c[0])
            n = np.linalg.norm(axis)
            if n > 1e-6:
                axis = axis / n
                p0 = float(np.dot(start - pivot, axis))
                p1 = float(np.dot(cur - pivot, axis))
                if abs(p0) > 1e-3:
                    clip.set_transform(kind, max(0.01, v0[kind] * p1 / p0))
        self.overlay.update()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        hit = self._hit(e.position())
        clip = self.clip()
        if hit is not None and clip is not None and hit[0] == "rotate":
            clip.set_transform("rotation", 0.0)
            return
        super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        clip = self.clip()
        moves = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        if clip is None or e.key() not in moves:
            return super().keyPressEvent(e)
        step = 10.0 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0
        W, H = self._comp()
        dx, dy = moves[e.key()]
        clip.set_transform("pos_x", clip.transform.pos_x + dx * step / W)
        clip.set_transform("pos_y", clip.transform.pos_y + dy * step / H)
