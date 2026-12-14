"""Interactive mapping editor drawn over the live output render.

Tools:  V select/transform · R rectangle (Shift = square) · E ellipse (Shift = circle)
        P polygon (click points, double-click / Enter / click first point to close)
        W toggle perspective-warp handles of the selected surface
Select: drag inside = move (Shift = axis lock) · vertex handles = reshape (corner pin)
        bbox corners = scale (Shift = uniform) · round handle = rotate (Shift = 15° steps)
        double-click an edge = insert vertex · right-click = context menu
Keys:   Del delete · Ctrl+D duplicate · arrows nudge (Shift = 10 px) · Ctrl+Z / Ctrl+Y
"""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QMenu

from lumina.mapping import geometry as geo
from lumina.mapping.model import MappingModel
from lumina.mapping.surface import Surface
from lumina.render.views import TextureView, letterbox
from lumina.ui import theme
from lumina.ui.library_panel import media_ids_from_mime

SELECT, RECT, ELLIPSE, POLYGON = "select", "rect", "ellipse", "polygon"
HANDLE = 5.0        # half size in px
HIT = 9.0           # hit radius in px
ROT_OFFSET = 26.0   # rotation handle distance above bbox


class MappingEditor(TextureView):
    tool_changed = Signal(str)
    warp_mode_changed = Signal(bool)
    media_dropped = Signal(str, str)   # surface uid, media id

    def __init__(self, engine, mapping: MappingModel, parent=None):
        super().__init__(engine, engine.output_texture, parent)
        self.mapping = mapping
        self.margin = 18
        self.tool = SELECT
        self.warp_mode = False
        self._drag: dict | None = None
        self._draft: list[np.ndarray] = []
        self._hover: np.ndarray | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        mapping.surfaces_changed.connect(self.overlay.update)
        mapping.surface_changed.connect(lambda _: self.overlay.update())
        mapping.current_changed.connect(lambda _: self.overlay.update())
        mapping.settings_changed.connect(self.overlay.update)

    # --- coordinate mapping ----------------------------------------------------
    def canvas_rect(self) -> QRectF:
        cw, ch = self.mapping.canvas_size
        m = self.margin
        return letterbox(cw, ch, self.width() - 2 * m, self.height() - 2 * m).translated(m, m)

    def to_widget(self, p) -> QPointF:
        r = self.canvas_rect()
        return QPointF(r.x() + p[0] * r.width(), r.y() + p[1] * r.height())

    def to_norm(self, pos: QPointF) -> np.ndarray:
        r = self.canvas_rect()
        return np.array([(pos.x() - r.x()) / max(r.width(), 1), (pos.y() - r.y()) / max(r.height(), 1)])

    def _px(self) -> np.ndarray:
        """Size of one widget pixel in normalized units."""
        r = self.canvas_rect()
        return np.array([1 / max(r.width(), 1), 1 / max(r.height(), 1)])

    def _dist(self, a: QPointF, b: QPointF) -> float:
        return math.hypot(a.x() - b.x(), a.y() - b.y())

    # --- tools -----------------------------------------------------------------
    def set_tool(self, tool: str) -> None:
        if tool != self.tool:
            self.tool = tool
            self._draft = []
            self.setCursor(Qt.CursorShape.ArrowCursor if tool == SELECT else Qt.CursorShape.CrossCursor)
            self.tool_changed.emit(tool)
            self.overlay.update()

    def set_warp_mode(self, on: bool) -> None:
        if on != self.warp_mode:
            self.warp_mode = on
            self.warp_mode_changed.emit(on)
            self.overlay.update()

    # --- geometry helpers for the current surface -----------------------------------
    def _bbox_widget(self, s: Surface) -> QRectF:
        x0, y0, x1, y1 = geo.bounds(s.points)
        a, b = self.to_widget((x0, y0)), self.to_widget((x1, y1))
        return QRectF(a, b).normalized()

    def _scale_handles(self, s: Surface) -> list[QPointF]:
        r = self._bbox_widget(s)
        return [r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()]

    def _rotate_handle(self, s: Surface) -> QPointF:
        r = self._bbox_widget(s)
        return QPointF(r.center().x(), r.top() - ROT_OFFSET)

    def _hit_test(self, pos: QPointF) -> dict | None:
        """Return the interactive element under `pos` for the current surface."""
        s = self.mapping.current
        if s is not None:
            if self.warp_mode:
                for i, p in enumerate(s.warp):
                    if self._dist(self.to_widget(p), pos) <= HIT:
                        return {"kind": "warp", "index": i}
            else:
                if self._dist(self._rotate_handle(s), pos) <= HIT:
                    return {"kind": "rotate"}
            for i, p in enumerate(s.points):
                if self._dist(self.to_widget(p), pos) <= HIT:
                    return {"kind": "vertex", "index": i}
            if not self.warp_mode:
                for i, h in enumerate(self._scale_handles(s)):
                    if self._dist(h, pos) <= HIT:
                        return {"kind": "scale", "index": i}
        n = self.to_norm(pos)
        for surf in reversed(self.mapping.surfaces):
            if surf.contains(n):
                return {"kind": "move", "uid": surf.uid}
        return None

    # --- mouse ------------------------------------------------------------------
    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        n = self.to_norm(pos)
        if e.button() == Qt.MouseButton.RightButton:
            self._context_menu(e)
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool in (RECT, ELLIPSE):
            self._draft = [n, n.copy()]
        elif self.tool == POLYGON:
            if len(self._draft) >= 3 and self._dist(self.to_widget(self._draft[0]), pos) <= HIT:
                self._finish_polygon()
            else:
                self._draft.append(n)
        else:
            hit = self._hit_test(pos)
            if hit is None:
                self.mapping.set_current(None)
                self._drag = None
            else:
                if hit["kind"] == "move":
                    self.mapping.set_current(hit["uid"])
                s = self.mapping.current
                hit.update(start=n, start_w=pos, points=s.points.copy(), warp=s.warp.copy(), undo=False,
                           kind_before=s.kind, center=s.center())
                if hit["kind"] == "scale":
                    corners = [np.array(c) for c in geo.rect_points(*geo.bounds(s.points))]
                    hit["origin"] = corners[(hit["index"] + 2) % 4]
                    hit["corner"] = corners[hit["index"]]
                self._drag = hit
        self.overlay.update()

    def mouseMoveEvent(self, e):
        pos = e.position()
        n = self.to_norm(pos)
        self._hover = n
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self.tool in (RECT, ELLIPSE) and len(self._draft) == 2 and e.buttons() & Qt.MouseButton.LeftButton:
            self._draft[1] = self._constrain_square(self._draft[0], n) if shift else n
        elif self._drag is not None and e.buttons() & Qt.MouseButton.LeftButton:
            self._apply_drag(n, shift)
        elif self.tool == SELECT:
            hit = self._hit_test(pos)
            cursors = {"vertex": Qt.CursorShape.CrossCursor, "warp": Qt.CursorShape.CrossCursor,
                       "rotate": Qt.CursorShape.PointingHandCursor, "move": Qt.CursorShape.SizeAllCursor,
                       "scale": Qt.CursorShape.SizeFDiagCursor}
            self.setCursor(cursors.get(hit["kind"], Qt.CursorShape.ArrowCursor) if hit else Qt.CursorShape.ArrowCursor)
        self.overlay.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool in (RECT, ELLIPSE) and len(self._draft) == 2:
            a, b = self._draft
            self._draft = []
            size_px = np.abs(b - a) / self._px()
            if size_px.min() >= 6:
                self.mapping.push_undo()
                name = self.mapping.next_name()
                if self.tool == RECT:
                    s = Surface.rectangle(name, a[0], a[1], b[0], b[1])
                else:
                    c, r = (a + b) / 2, np.abs(b - a) / 2
                    s = Surface.ellipse(name, c[0], c[1], r[0], r[1])
                self.mapping.add(s)
                self.set_tool(SELECT)
        self._drag = None
        self.overlay.update()

    def mouseDoubleClickEvent(self, e):
        if self.tool == POLYGON:
            # Qt delivers the second click as this event (no extra press): add it, then close
            pos = e.position()
            if not self._draft or self._dist(self.to_widget(self._draft[-1]), pos) > HIT:
                self._draft.append(self.to_norm(pos))
            self._finish_polygon()
            return
        s = self.mapping.current
        if self.tool == SELECT and s is not None:
            pos = e.position()
            pts = [self.to_widget(p) for p in s.points]
            for i in range(len(pts)):
                a, b = pts[i], pts[(i + 1) % len(pts)]
                if geo.distance_to_segment((pos.x(), pos.y()), (a.x(), a.y()), (b.x(), b.y())) <= HIT:
                    self.mapping.push_undo()
                    s.insert_vertex(i + 1, self.to_norm(pos))
                    self.mapping.notify(s.uid)
                    return

    def _constrain_square(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        cw, ch = self.mapping.canvas_size
        d = (b - a) * (cw, ch)
        m = max(abs(d[0]), abs(d[1]))
        d = np.array([math.copysign(m, d[0] or 1), math.copysign(m, d[1] or 1)])
        return a + d / (cw, ch)

    def _apply_drag(self, n: np.ndarray, shift: bool) -> None:
        d = self._drag
        s = self.mapping.current
        if s is None:
            return
        if not d["undo"]:
            if np.all(np.abs((n - d["start"]) / self._px()) < 2):
                return  # ignore jitter until the drag really starts
            # push the pre-drag state
            cur_p, cur_w, cur_k = s.points, s.warp, s.kind
            s.points, s.warp, s.kind = d["points"], d["warp"], d["kind_before"]
            self.mapping.push_undo()
            s.points, s.warp, s.kind = cur_p, cur_w, cur_k
            d["undo"] = True
        canvas = self.mapping.canvas_size
        kind = d["kind"]
        if kind == "move":
            delta = n - d["start"]
            if shift:
                px = delta * canvas
                delta = np.array([delta[0], 0.0]) if abs(px[0]) > abs(px[1]) else np.array([0.0, delta[1]])
            s.points, s.warp = d["points"] + delta, d["warp"] + delta
        elif kind == "vertex":
            s.move_vertex(d["index"], n)
        elif kind == "warp":
            s.move_warp_corner(d["index"], n)
        elif kind == "rotate":
            c = d["center"]
            v0 = (d["start"] - c) * canvas
            v1 = (n - c) * canvas
            angle = math.atan2(v1[1], v1[0]) - math.atan2(v0[1], v0[0])
            if shift:
                angle = round(angle / math.radians(15)) * math.radians(15)
            s.points, s.warp = d["points"].copy(), d["warp"].copy()
            s.rotate(angle, canvas, c)
        elif kind == "scale":
            o, c0 = d["origin"], d["corner"]
            den = c0 - o
            sx = (n[0] - o[0]) / den[0] if abs(den[0]) > 1e-9 else 1.0
            sy = (n[1] - o[1]) / den[1] if abs(den[1]) > 1e-9 else 1.0
            if shift:
                k = max(abs(sx), abs(sy))
                sx, sy = math.copysign(k, sx), math.copysign(k, sy)
            s.points, s.warp = d["points"].copy(), d["warp"].copy()
            s.scale(sx, sy, o)
        self.mapping.notify(s.uid)

    def _finish_polygon(self) -> None:
        pts = self._draft
        self._draft = []
        if len(pts) >= 3:
            self.mapping.push_undo()
            self.mapping.add(Surface.polygon(self.mapping.next_name(), np.array(pts)))
            self.set_tool(SELECT)
        self.overlay.update()

    # --- keyboard -----------------------------------------------------------------
    def keyPressEvent(self, e):
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        s = self.mapping.current
        if self.tool == POLYGON and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._finish_polygon()
        elif key == Qt.Key.Key_Escape:
            if self._draft:
                self._draft = []
            elif self.tool != SELECT:
                self.set_tool(SELECT)
            else:
                self.mapping.set_current(None)
        elif self.tool == POLYGON and key == Qt.Key.Key_Backspace and self._draft:
            self._draft.pop()
        elif ctrl and key == Qt.Key.Key_Z:
            self.mapping.undo()
        elif ctrl and key == Qt.Key.Key_Y:
            self.mapping.redo()
        elif ctrl and key == Qt.Key.Key_D and s is not None:
            self.mapping.push_undo()
            self.mapping.duplicate(s.uid)
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and s is not None:
            self.mapping.push_undo()
            self.mapping.remove(s.uid)
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down) and s is not None:
            step = (10 if mods & Qt.KeyboardModifier.ShiftModifier else 1) / np.array(self.mapping.canvas_size)
            dx = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(key, 0) * step[0]
            dy = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(key, 0) * step[1]
            if not e.isAutoRepeat():
                self.mapping.push_undo()
            s.translate(dx, dy)
            self.mapping.notify(s.uid)
        elif not ctrl and key == Qt.Key.Key_V:
            self.set_tool(SELECT)
        elif not ctrl and key == Qt.Key.Key_R:
            self.set_tool(RECT)
        elif not ctrl and key == Qt.Key.Key_E:
            self.set_tool(ELLIPSE)
        elif not ctrl and key == Qt.Key.Key_P:
            self.set_tool(POLYGON)
        elif not ctrl and key == Qt.Key.Key_W:
            self.set_warp_mode(not self.warp_mode)
        else:
            super().keyPressEvent(e)
            return
        self.overlay.update()

    # --- context menu / drops -------------------------------------------------------
    def _context_menu(self, e):
        pos = e.position()
        hit = self._hit_test(pos)
        if hit and hit["kind"] == "move":
            self.mapping.set_current(hit["uid"])
        s = self.mapping.current
        if s is None:
            return
        menu = QMenu(self)
        if hit and hit["kind"] == "vertex":
            idx = hit["index"]

            def remove_vertex():
                self.mapping.push_undo()
                if s.remove_vertex(idx):
                    self.mapping.notify(s.uid)
            menu.addAction("Delete vertex", remove_vertex).setEnabled(len(s.points) > 3)
            menu.addSeparator()
        menu.addAction("Edit perspective warp (W)", lambda: self.set_warp_mode(not self.warp_mode))
        reset = menu.addAction("Reset warp to bounds", lambda: (self.mapping.push_undo(), s.reset_warp(),
                                                                 self.mapping.notify(s.uid)))
        reset.setEnabled(not s.warp_linked)
        menu.addSeparator()
        menu.addAction("Duplicate (Ctrl+D)", lambda: (self.mapping.push_undo(), self.mapping.duplicate(s.uid)))
        menu.addAction("Delete (Del)", lambda: (self.mapping.push_undo(), self.mapping.remove(s.uid)))
        menu.exec(self.mapToGlobal(pos.toPoint()))

    def dragEnterEvent(self, e):
        if media_ids_from_mime(e.mimeData()):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        n = self.to_norm(e.position())
        if any(s.contains(n) for s in self.mapping.surfaces):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        ids = media_ids_from_mime(e.mimeData())
        n = self.to_norm(e.position())
        target = next((s for s in reversed(self.mapping.surfaces) if s.contains(n)), None)
        if ids and target is not None:
            self.mapping.set_current(target.uid)
            self.media_dropped.emit(target.uid, ids[0])
            e.acceptProposedAction()

    # --- painting -----------------------------------------------------------------
    def paint_overlay(self, p: QPainter) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cr = self.canvas_rect()
        p.setPen(QPen(QColor(theme.BG4), 1, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(cr)
        cw, ch = self.mapping.canvas_size
        f = QFont(p.font())
        f.setPointSizeF(7.5)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT_FAINT))
        status = f"Output canvas {cw}×{ch}"
        if not self.mapping.enabled:
            status += "  —  mapping OFF (output shows composition)"
        p.drawText(QPointF(cr.x(), cr.y() - 5), status)

        cur = self.mapping.current
        for s in self.mapping.surfaces:
            if s is not cur:
                self._paint_surface(p, s, False)
        if cur is not None:
            self._paint_surface(p, cur, True)
        self._paint_draft(p)

    def _poly(self, pts) -> QPolygonF:
        return QPolygonF([self.to_widget(pt) for pt in pts])

    def _paint_surface(self, p: QPainter, s: Surface, selected: bool) -> None:
        poly = self._poly(s.points)
        col = QColor(theme.ACCENT) if selected else QColor(255, 255, 255, 150)
        pen = QPen(col, 2 if selected else 1.2)
        if not s.enabled:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setColor(QColor(theme.TEXT_FAINT))
        p.setPen(pen)
        fill = QColor(theme.ACCENT)
        fill.setAlpha(28 if selected else 0)
        p.setBrush(fill)
        p.drawPolygon(poly)

        # name tag
        c = self.to_widget(s.center())
        text = s.name
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(text) + 10
        tag = QRectF(c.x() - tw / 2, c.y() - 9, tw, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 160))
        p.drawRoundedRect(tag, 3, 3)
        p.setPen(QColor(theme.ACCENT) if selected else QColor(theme.TEXT))
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, text)

        if not selected:
            return
        if self.warp_mode:
            wp = self._poly(s.warp)
            p.setPen(QPen(QColor(theme.WARN), 1.5, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(wp)
            p.setPen(QPen(QColor("#000"), 1))
            p.setBrush(QColor(theme.WARN))
            for pt in wp:
                p.drawEllipse(pt, HANDLE + 1, HANDLE + 1)
        else:
            r = self._bbox_widget(s)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(r)
            rh = self._rotate_handle(s)
            p.drawLine(QPointF(r.center().x(), r.top()), rh)
            p.setPen(QPen(QColor(theme.ACCENT), 1.5))
            p.setBrush(QColor(theme.BG0))
            p.drawEllipse(rh, HANDLE + 1, HANDLE + 1)
            for h in self._scale_handles(s):
                p.drawRect(QRectF(h.x() - HANDLE + 1, h.y() - HANDLE + 1, 2 * HANDLE - 2, 2 * HANDLE - 2))
        p.setPen(QPen(QColor(theme.ACCENT), 1.2))
        p.setBrush(QColor("white"))
        many = len(s.points) > 24
        for pt in poly:
            h = HANDLE - (2 if many else 0)
            p.drawRect(QRectF(pt.x() - h, pt.y() - h, 2 * h, 2 * h))

    def _paint_draft(self, p: QPainter) -> None:
        if not self._draft:
            return
        pen = QPen(QColor(theme.WARN), 1.5, Qt.PenStyle.DashLine)
        p.setPen(pen)
        fill = QColor(theme.WARN)
        fill.setAlpha(30)
        p.setBrush(fill)
        if self.tool in (RECT, ELLIPSE) and len(self._draft) == 2:
            r = QRectF(self.to_widget(self._draft[0]), self.to_widget(self._draft[1])).normalized()
            p.drawRect(r) if self.tool == RECT else p.drawEllipse(r)
            cw, ch = self.mapping.canvas_size
            size = np.abs(self._draft[1] - self._draft[0]) * (cw, ch)
            p.setPen(QColor(theme.WARN))
            p.drawText(r.bottomRight() + QPointF(6, 14), f"{size[0]:.0f}×{size[1]:.0f}")
        elif self.tool == POLYGON:
            pts = [self.to_widget(pt) for pt in self._draft]
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            if self._hover is not None:
                path.lineTo(self.to_widget(self._hover))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setBrush(QBrush(QColor(theme.WARN)))
            for i, pt in enumerate(pts):
                p.drawEllipse(pt, HANDLE + (2 if i == 0 else 0), HANDLE + (2 if i == 0 else 0))
