"""Vector icons drawn with QPainter (no image assets needed, crisp at any DPI)."""

from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from lumina.ui import theme

SIZE = 32  # drawn at 2x, shown at 16


def _pen(color, width=2.6):
    p = QPen(QColor(color), width)
    p.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return p


def _draw(name: str, p: QPainter, c: str) -> None:
    s = SIZE
    m = s / 2
    p.setPen(_pen(c))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if name == "play":
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(10, 7), QPointF(25, 16), QPointF(10, 25)]))
    elif name == "next":
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(8, 7), QPointF(20, 16), QPointF(8, 25)]))
        p.drawRoundedRect(QRectF(21, 7, 4, 18), 1, 1)
    elif name == "pause":
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(9, 7, 5, 18), 1, 1); p.drawRoundedRect(QRectF(18, 7, 5, 18), 1, 1)
    elif name == "restart":
        p.drawArc(QRectF(7, 7, 18, 18), 60 * 16, 290 * 16)
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(19, 4), QPointF(26, 9), QPointF(18, 12)]))
    elif name == "loop":
        path = QPainterPath()
        path.addRoundedRect(QRectF(6, 9, 20, 14), 6, 6)
        p.drawPath(path)
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(17, 5), QPointF(22, 9), QPointF(17, 13)]))
    elif name in ("eye", "eye_off"):
        path = QPainterPath(QPointF(4, 16))
        path.quadTo(16, 4, 28, 16)
        path.quadTo(16, 28, 4, 16)
        p.drawPath(path)
        p.setBrush(QColor(c)); p.drawEllipse(QPointF(16, 16), 3.5, 3.5)
        if name == "eye_off":
            p.setPen(_pen(theme.DANGER, 3)); p.drawLine(QPointF(6, 26), QPointF(26, 6))
    elif name in ("speaker", "speaker_off"):
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(5, 12), QPointF(10, 12), QPointF(17, 6), QPointF(17, 26),
                                 QPointF(10, 20), QPointF(5, 20)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "speaker":
            p.setPen(_pen(c)); p.drawArc(QRectF(14, 10, 10, 12), -60 * 16, 120 * 16)
            p.drawArc(QRectF(14, 6, 15, 20), -60 * 16, 120 * 16)
        else:
            p.setPen(_pen(theme.DANGER, 2.6)); p.drawLine(QPointF(21, 12), QPointF(28, 20))
            p.drawLine(QPointF(28, 12), QPointF(21, 20))
    elif name == "plus":
        p.drawLine(QPointF(m, 7), QPointF(m, 25)); p.drawLine(QPointF(7, m), QPointF(25, m))
    elif name == "close":
        p.drawLine(QPointF(9, 9), QPointF(23, 23)); p.drawLine(QPointF(23, 9), QPointF(9, 23))
    elif name == "up":
        p.drawPolyline(QPolygonF([QPointF(8, 20), QPointF(16, 11), QPointF(24, 20)]))
    elif name == "down":
        p.drawPolyline(QPolygonF([QPointF(8, 12), QPointF(16, 21), QPointF(24, 12)]))
    elif name == "trash":
        p.drawLine(QPointF(7, 9), QPointF(25, 9)); p.drawLine(QPointF(13, 9), QPointF(13, 6))
        p.drawLine(QPointF(13, 6), QPointF(19, 6)); p.drawLine(QPointF(19, 6), QPointF(19, 9))
        p.drawPolyline(QPolygonF([QPointF(9, 12), QPointF(10.5, 26), QPointF(21.5, 26), QPointF(23, 12)]))
    elif name == "select":
        p.setBrush(QColor(c))
        p.drawPolygon(QPolygonF([QPointF(9, 5), QPointF(9, 24), QPointF(14, 19), QPointF(18, 27),
                                 QPointF(21, 25.5), QPointF(17, 18), QPointF(24, 18)]))
    elif name == "rect":
        p.drawRect(QRectF(6, 8, 20, 16))
    elif name == "ellipse":
        p.drawEllipse(QRectF(5, 8, 22, 16))
    elif name == "polygon":
        pts = [QPointF(7, 22), QPointF(10, 8), QPointF(20, 6), QPointF(26, 16), QPointF(17, 26)]
        p.drawPolygon(QPolygonF(pts))
        p.setBrush(QColor(c))
        for pt in pts:
            p.drawEllipse(pt, 2, 2)
    elif name == "warp":
        pts = [QPointF(6, 8), QPointF(26, 5), QPointF(23, 27), QPointF(9, 23)]
        p.setPen(_pen(theme.WARN)); p.drawPolygon(QPolygonF(pts))
        p.setBrush(QColor(theme.WARN))
        for pt in pts:
            p.drawEllipse(pt, 2.5, 2.5)
    elif name == "duplicate":
        p.drawRoundedRect(QRectF(11, 11, 15, 15), 2, 2); p.drawPolyline(QPolygonF(
            [QPointF(7, 21), QPointF(6, 21), QPointF(6, 6), QPointF(21, 6), QPointF(21, 7)]))
    elif name == "import":
        p.drawLine(QPointF(m, 5), QPointF(m, 19))
        p.drawPolyline(QPolygonF([QPointF(10, 13), QPointF(16, 19), QPointF(22, 13)]))
        p.drawPolyline(QPolygonF([QPointF(6, 20), QPointF(6, 26), QPointF(26, 26), QPointF(26, 20)]))
    elif name == "grid":
        for i in (6, 16, 26):
            p.drawLine(QPointF(i, 6), QPointF(i, 26)); p.drawLine(QPointF(6, i), QPointF(26, i))
    elif name == "output":
        p.drawRoundedRect(QRectF(4, 7, 24, 15), 2, 2)
        p.drawLine(QPointF(12, 26), QPointF(20, 26)); p.drawLine(QPointF(m, 22), QPointF(m, 26))
    elif name == "fx":
        f = p.font(); f.setPixelSize(17); f.setBold(True); f.setItalic(True); p.setFont(f)
        p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, "fx")
    elif name == "reset":
        p.drawArc(QRectF(7, 7, 18, 18), 90 * 16, 270 * 16)
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(16, 3), QPointF(16, 11), QPointF(11, 7)]))
    elif name == "save":
        p.drawRoundedRect(QRectF(6, 6, 20, 20), 2, 2); p.drawRect(QRectF(11, 6, 10, 6))
    elif name == "folder":
        p.drawPolyline(QPolygonF([QPointF(5, 25), QPointF(5, 8), QPointF(12, 8), QPointF(15, 11),
                                  QPointF(27, 11), QPointF(27, 25), QPointF(5, 25)]))
    elif name == "menu":
        p.setBrush(QColor(c)); p.setPen(Qt.PenStyle.NoPen)
        for x in (9, 16, 23):
            p.drawEllipse(QPointF(x, m), 2.2, 2.2)
    else:
        p.drawEllipse(QRectF(8, 8, 16, 16))


@lru_cache(maxsize=None)
def icon(name: str, color: str = theme.TEXT) -> QIcon:
    result = QIcon()
    for mode, col in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, theme.TEXT_FAINT),
                      (QIcon.Mode.Selected, "#ffffff"), (QIcon.Mode.Active, color)):
        pm = QPixmap(SIZE, SIZE)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _draw(name, p, col)
        p.end()
        pm.setDevicePixelRatio(2.0)
        result.addPixmap(pm, mode, QIcon.State.Off)
        result.addPixmap(pm, mode, QIcon.State.On)
    return result


def app_icon() -> QIcon:
    pm = QPixmap(256, 256)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(theme.BG0)); p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(8, 8, 240, 240), 48, 48)
    colors = ["#22b8cf", "#f0a030", "#e5484d"]
    for i, col in enumerate(colors):
        a = math.radians(90 + i * 120)
        c = QPointF(128 + 34 * math.cos(a), 128 - 34 * math.sin(a))
        col = QColor(col); col.setAlpha(190)
        p.setBrush(col)
        p.drawEllipse(c, 62, 62)
    p.end()
    return QIcon(pm)
