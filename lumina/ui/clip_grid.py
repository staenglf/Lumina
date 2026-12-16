"""Clip grid panel (Resolume-style deck): layers vertically, columns horizontally.

* Layer headers (left, fixed): name, visibility, play/pause, restart, mute, clear, opacity,
  blend mode, volume and playback position of the layer's active clip.
* Column headers (top): click launches the whole column, right-click edits columns.
* Cells: one clip each, with thumbnail / live preview, name, input type and FX badge. Clips with
  effects show a still thumbnail rendered through their effect chain (updated when the chain changes).
  Click = launch, click on the running clip = stop (Ctrl+click = select only), drag = move (Ctrl = copy), drop library media to
  create clips, Del / Ctrl+C / Ctrl+V / Ctrl+D, right-click menu.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QMimeData, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QImage, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QMenu, QPushButton, QScrollArea, QSlider,
                               QVBoxLayout, QWidget)

from lumina.clips.clip import Clip
from lumina.core.enums import BLEND_MODES, GLOBAL_TRANSITION, TRANSITIONS
from lumina.layers.layer import Layer
from lumina.media.frame_preview import frame_to_qimage
from lumina.media.item import CAMERA, IMAGE, NDI, VIDEO
from lumina.ui import theme
from lumina.ui.icons import icon
from lumina.ui.library_panel import media_ids_from_mime
from lumina.ui.widgets import PositionBar, Toolbar, ValueSlider, tool_button, ui_clock

CLIP_MIME = "application/x-lumina-clip"
HEADER_W = 270
COLHEAD_H = 24
GAP = 3
MIN_CELL_H = 74


def clip_from_mime(mime: QMimeData) -> tuple[str, int] | None:
    if mime.hasFormat(CLIP_MIME):
        layer_uid, col = bytes(mime.data(CLIP_MIME)).decode().split("\n")
        return layer_uid, int(col)
    return None


# ----------------------------------------------------------------------------- layer header
class LayerHeader(QFrame):
    def __init__(self, layer: Layer, panel: "ClipGridPanel"):
        super().__init__()
        self.layer = layer
        self.panel = panel
        self.setObjectName("strip")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.setFixedWidth(HEADER_W)

        self.name = QLabel(layer.name)
        self.name.setObjectName("title")
        self.name.setMinimumWidth(60)
        self.btn_visible = tool_button("eye", "Visible in composition", checkable=True, size=20)
        self.btn_play = tool_button("play", "Play / Pause (Space)", checkable=True, size=20)
        self.btn_restart = tool_button("restart", "Restart active clip", size=20)
        self.btn_mute = tool_button("speaker", "Mute", checkable=True, size=20)
        self.btn_clear = tool_button("close", "Clear layer (stop the active clip)", size=20)
        row1 = QHBoxLayout()
        row1.setSpacing(2)
        row1.addWidget(self.name, 1)
        for b in (self.btn_visible, self.btn_play, self.btn_restart, self.btn_mute, self.btn_clear):
            row1.addWidget(b)

        self.opacity = ValueSlider("Opacity", 0, 1, layer.opacity, default=1.0, decimals=0, suffix=" %",
                                   display_scale=100)
        self.opacity.address = f"layer:{layer.uid}:opacity"
        self.blend = QComboBox()
        self.blend.addItems(BLEND_MODES)
        self.blend.setFixedWidth(86)
        self.blend.setToolTip("Layer blend mode")
        row2 = QHBoxLayout()
        row2.setSpacing(3)
        row2.addWidget(self.opacity, 1)
        row2.addWidget(self.blend)

        self.volume = ValueSlider("Vol", 0, 1, layer.volume, default=1.0, decimals=0, suffix="%", display_scale=100)
        self.volume.setFixedWidth(74)
        self.volume.address = f"layer:{layer.uid}:volume"
        self.position = PositionBar()
        self.time_label = QLabel("")
        self.time_label.setObjectName("dim")
        self.time_label.setFixedWidth(64)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row3 = QHBoxLayout()
        row3.setSpacing(4)
        row3.addWidget(self.volume)
        row3.addWidget(self.position, 1)
        row3.addWidget(self.time_label)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 3, 5, 3)
        lay.setSpacing(2)
        lay.addLayout(row1)
        lay.addLayout(row2)
        lay.addLayout(row3)

        self.btn_visible.toggled.connect(lambda v: layer.set("visible", v))
        self.btn_play.toggled.connect(lambda v: layer.set("playing", v))
        self.btn_restart.clicked.connect(lambda: panel.services.playback.restart(layer.uid))
        self.btn_mute.toggled.connect(lambda v: layer.set("muted", v))
        self.btn_clear.clicked.connect(lambda: layer.clear())
        self.opacity.valueChanged.connect(lambda v: layer.set("opacity", v))
        self.volume.valueChanged.connect(lambda v: layer.set("volume", v))
        self.blend.currentTextChanged.connect(lambda t: layer.set("blend_mode", t))
        self.position.seekRequested.connect(self._seek)
        layer.changed.connect(self._sync)
        self._sync()

    def _sync(self, prop: str | None = None):
        l = self.layer
        for w, v in ((self.btn_visible, l.visible), (self.btn_play, l.playing), (self.btn_mute, l.muted)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        self.btn_visible.setIcon(icon("eye" if l.visible else "eye_off"))
        self.btn_play.setIcon(icon("pause" if l.playing else "play"))
        self.btn_mute.setIcon(icon("speaker_off" if l.muted else "speaker"))
        self.opacity.setValue(l.opacity)
        self.volume.setValue(l.volume)
        self.blend.blockSignals(True)
        self.blend.setCurrentText(l.blend_mode)
        self.blend.blockSignals(False)
        self.name.setText(l.name)
        tr = l.transition if l.transition != GLOBAL_TRANSITION else "global transition"
        self.name.setToolTip(f"{l.name} — {tr}")

    def set_selected(self, selected: bool):
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def update_position(self):
        src = self.panel.services.playback.source_for(self.layer.uid)
        if src is None or getattr(src, "live", False) or src.duration <= 0:
            self.position.set_fraction(0, active=False)
            self.time_label.setText("live" if src is not None and getattr(src, "live", False)
                                    else ("still" if src is not None else ""))
            return
        pos, dur = src.position(), src.duration
        self.position.set_fraction(pos / dur)
        self.time_label.setText(f"{pos:.1f}/{dur:.1f}s")

    def _seek(self, fraction: float):
        src = self.panel.services.playback.source_for(self.layer.uid)
        if src is not None and src.duration > 0:
            src.seek(fraction * src.duration)

    def mousePressEvent(self, e):
        self.panel.session.layers.set_current(self.layer.uid)
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.rename()

    def rename(self):
        name, ok = QInputDialog.getText(self, "Rename layer", "Name:", text=self.layer.name)
        if ok and name.strip():
            self.layer.set("name", name.strip())

    def _menu(self, pos):
        stack = self.panel.session.layers
        layer = self.layer
        menu = QMenu(self)
        menu.addAction("Rename…", self.rename)
        menu.addAction("Move up", lambda: stack.move(layer.uid, stack.index_of(layer.uid) + 1))
        menu.addAction("Move down", lambda: stack.move(layer.uid, stack.index_of(layer.uid) - 1))
        menu.addAction("Duplicate layer", lambda: self.panel.duplicate_layer(layer))
        tm = menu.addMenu("Transition")
        for name in (GLOBAL_TRANSITION,) + TRANSITIONS:
            a = tm.addAction(name if name != GLOBAL_TRANSITION else "Global (deck default)",
                             lambda n=name: layer.set("transition", n))
            a.setCheckable(True)
            a.setChecked(layer.transition == name)
        tm.addSeparator()
        tm.addAction(f"Duration… ({layer.transition_duration:.2f} s)", self._set_duration)
        learn = menu.addMenu("MIDI / OSC Learn")
        control = self.panel.services.control
        for prop, label in (("opacity", "Opacity"), ("volume", "Volume"), ("visible", "Visible (toggle)"),
                            ("playing", "Play / Pause (toggle)"), ("muted", "Mute (toggle)"), ("clear", "Clear")):
            learn.addAction(label, lambda p=prop: control.start_learn(f"layer:{layer.uid}:{p}"))
        menu.addSeparator()
        menu.addAction("Clear layer", layer.clear)
        menu.addAction("Remove layer", lambda: stack.remove(layer.uid))
        menu.exec(self.mapToGlobal(pos))

    def _set_duration(self):
        v, ok = QInputDialog.getDouble(self, "Transition duration", "Seconds:", self.layer.transition_duration,
                                       0.0, 10.0, 2)
        if ok:
            self.layer.set("transition_duration", v)


# ----------------------------------------------------------------------------- grid canvas
class GridCanvas(QWidget):
    """Custom-painted cells (fast with many clips)."""

    def __init__(self, panel: "ClipGridPanel"):
        super().__init__()
        self.panel = panel
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._hover: tuple[int, int] | None = None
        self._drop: tuple[int, int] | None = None
        self._press: tuple[QPoint, str, int] | None = None
        self._release_clears: tuple[str, int] | None = None

    # geometry ----------------------------------------------------------------
    def rows(self) -> list[Layer]:
        return list(reversed(self.panel.session.layers.layers))

    def cell_rect(self, row: int, col: int) -> QRect:
        p = self.panel
        return QRect(col * (p.cell_w + GAP), row * (p.cell_h + GAP), p.cell_w, p.cell_h)

    def cell_at(self, pos: QPoint) -> tuple[int, int] | None:
        p = self.panel
        col = pos.x() // (p.cell_w + GAP)
        row = pos.y() // (p.cell_h + GAP)
        if 0 <= row < len(self.rows()) and 0 <= col < len(p.session.layers.columns):
            if self.cell_rect(row, col).contains(pos):
                return row, col
        return None

    def sizeHint(self) -> QSize:
        p = self.panel
        cols = len(p.session.layers.columns)
        return QSize(cols * (p.cell_w + GAP), max(1, len(self.rows())) * (p.cell_h + GAP))

    def update_size(self):
        self.setFixedSize(self.sizeHint())
        self.update()

    # painting ----------------------------------------------------------------
    def paintEvent(self, _):
        panel = self.panel
        session = panel.session
        deck = session.layers
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        small = QFont(p.font())
        small.setPointSizeF(7)
        small.setBold(True)
        normal = QFont(p.font())
        normal.setPointSizeF(8)
        xf = session.crossfader
        current = deck.current
        for row, layer in enumerate(self.rows()):
            for col in range(len(deck.columns)):
                r = self.cell_rect(row, col)
                if not r.intersects(self.visibleRegion().boundingRect()):
                    continue
                clip = layer.clip_at(col)
                selected = current is layer and deck.selected_column == col
                self._paint_cell(p, r, layer, col, clip, selected, small, normal, xf)
        p.end()

    def _paint_cell(self, p: QPainter, r: QRect, layer: Layer, col: int, clip: Clip | None, selected: bool,
                    small: QFont, normal: QFont, xf):
        panel = self.panel
        hovered = self._hover == (self.rows().index(layer), col)
        drop = self._drop == (self.rows().index(layer), col)
        active = clip is not None and layer.active_column == col
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.BG2 if clip else theme.BG1))
        p.drawRoundedRect(QRectF(r), 3, 3)
        if xf.enabled and col in (xf.column_a, xf.column_b):
            p.fillRect(r.adjusted(0, r.height() - 3, 0, 0), QColor(theme.WARN if col == xf.column_a else "#9b6dff"))
        if clip is None:
            if hovered or drop:
                p.setPen(QColor(theme.TEXT_FAINT))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, "+")
            if drop:
                p.setPen(QPen(QColor(theme.ACCENT), 1.5, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), 3, 3)
            return
        thumb = QRect(r.x() + 2, r.y() + 2, r.width() - 4, r.height() - 18)
        p.fillRect(thumb, QColor("#0a0a0b"))
        img = panel.clip_image(clip)
        item = panel.session.media.get(clip.media_id)
        if img is not None:
            s = img.size().scaled(thumb.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            src = QRect(0, 0, img.width(), img.height())
            # crop to fill the thumb rect
            kx, ky = img.width() / s.width(), img.height() / s.height()
            cw, ch = int(thumb.width() * kx), int(thumb.height() * ky)
            src = QRect((img.width() - cw) // 2, (img.height() - ch) // 2, cw, ch)
            p.drawImage(thumb, img, src)
        elif item is not None:
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(thumb, Qt.AlignmentFlag.AlignCenter, "live" if item.is_live else "…")
        if item is None or not item.ok:
            p.fillRect(thumb, QColor(229, 72, 77, 70))
        # badges
        p.setFont(small)
        kind = item.kind if item else ""
        badge = {VIDEO: "VID", IMAGE: "ANIM" if item and item.animated else "IMG", CAMERA: "CAM",
                 NDI: "NDI"}.get(kind, "—")
        color = {VIDEO: theme.ACCENT, IMAGE: theme.WARN, CAMERA: "#6ee06e", NDI: "#9b6dff"}.get(kind, theme.TEXT_DIM)
        br = QRect(thumb.x() + 3, thumb.y() + 3, 8 + 6 * len(badge), 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(br, 2, 2)
        p.setPen(QColor(color))
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)
        n_fx = sum(1 for e in clip.effects if e.enabled)
        if n_fx:
            fr = QRect(thumb.right() - 30, thumb.y() + 3, 28, 12)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(fr, 2, 2)
            p.setPen(QColor(theme.ACCENT))
            p.drawText(fr, Qt.AlignmentFlag.AlignCenter, f"FX{n_fx}")
        if not clip.transform.is_identity():
            tr = QRect(thumb.right() - 30, thumb.bottom() - 14, 28, 12)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(tr, 2, 2)
            p.setPen(QColor(theme.TEXT_DIM))
            p.drawText(tr, Qt.AlignmentFlag.AlignCenter, "XF")
        if active:
            tri = QPolygonF([QPoint(thumb.x() + 4, thumb.bottom() - 12), QPoint(thumb.x() + 4, thumb.bottom() - 2),
                             QPoint(thumb.x() + 12, thumb.bottom() - 7)])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawPolygon(tri)
        # name
        p.setFont(normal)
        name_rect = QRect(r.x() + 4, thumb.bottom() + 1, r.width() - 8, r.bottom() - thumb.bottom() - 1)
        p.setPen(QColor(theme.TEXT if active else theme.TEXT_DIM))
        name = p.fontMetrics().elidedText(clip.display_name(panel.session.media), Qt.TextElideMode.ElideRight,
                                          name_rect.width())
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        # frame
        p.setBrush(Qt.BrushStyle.NoBrush)
        if active:
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), 3, 3)
        elif layer.transition_from is clip:
            p.setPen(QPen(QColor(theme.ACCENT_DIM), 1.5, Qt.PenStyle.DashLine))
            p.drawRoundedRect(QRectF(r).adjusted(1, 1, -1, -1), 3, 3)
        if selected:
            p.setPen(QPen(QColor("white"), 1))
            p.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        elif hovered or drop:
            p.setPen(QPen(QColor(theme.BG4 if not drop else theme.ACCENT), 1))
            p.drawRoundedRect(QRectF(r).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)

    # mouse -------------------------------------------------------------------
    def mouseMoveEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell != self._hover:
            self._hover = cell
            self.update()
        if self._press and (e.buttons() & Qt.MouseButton.LeftButton):
            start, layer_uid, col = self._press
            if (e.position().toPoint() - start).manhattanLength() > 8:
                self._press = None
                self._release_clears = None
                self._start_drag(layer_uid, col)

    def leaveEvent(self, _):
        self._hover = None
        self.update()

    def mousePressEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell is None:
            return
        row, col = cell
        layer = self.rows()[row]
        deck = self.panel.session.layers
        if e.button() == Qt.MouseButton.LeftButton:
            deck.select_clip(layer.uid, col)
            clip = layer.clip_at(col)
            if clip is not None:
                self._press = (e.position().toPoint(), layer.uid, col)
                self._release_clears = None
                if not e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    if layer.active_column == col:
                        # clicking the running clip again stops it (on release, so dragging still works)
                        self._release_clears = (layer.uid, col)
                    else:
                        layer.trigger(col)
        elif e.button() == Qt.MouseButton.RightButton:
            deck.select_clip(layer.uid, col)
            self.panel.cell_menu(layer, col, e.globalPosition().toPoint())
        self.update()

    def mouseReleaseEvent(self, e):
        pending, self._release_clears = self._release_clears, None
        if pending is not None and self._press is not None and e.button() == Qt.MouseButton.LeftButton:
            layer = self.panel.session.layers.get(pending[0])
            if layer is not None and layer.active_column == pending[1]:
                layer.clear()
                self.update()
        self._press = None

    def mouseDoubleClickEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell is not None:
            layer = self.rows()[cell[0]]
            if layer.clip_at(cell[1]) is not None:
                self.panel.rename_clip(layer, cell[1])

    def keyPressEvent(self, e):
        deck = self.panel.session.layers
        layer, col = deck.current, deck.selected_column
        if layer is None or col is None:
            return super().keyPressEvent(e)
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            layer.remove_clip(col)
        elif e.matches(QKeySequence.StandardKey.Copy):
            self.panel.copy_clip(layer, col)
        elif e.matches(QKeySequence.StandardKey.Paste):
            self.panel.paste_clip(layer, col)
        elif e.key() == Qt.Key.Key_D and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            deck.duplicate_clip(layer.uid, col)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            layer.trigger(col)
        else:
            return super().keyPressEvent(e)
        self.update()

    # drag & drop ---------------------------------------------------------------
    def _start_drag(self, layer_uid: str, col: int):
        mime = QMimeData()
        mime.setData(CLIP_MIME, f"{layer_uid}\n{col}".encode())
        drag = QDrag(self)
        drag.setMimeData(mime)
        layer = self.panel.session.layers.get(layer_uid)
        clip = layer.clip_at(col) if layer else None
        img = self.panel.clip_image(clip) if clip else None
        if img is not None:
            drag.setPixmap(QPixmap.fromImage(img).scaled(96, 54, Qt.AspectRatioMode.KeepAspectRatio))
        drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction, Qt.DropAction.MoveAction)

    def dragEnterEvent(self, e):
        if media_ids_from_mime(e.mimeData()) or clip_from_mime(e.mimeData()):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        cell = self.cell_at(e.position().toPoint())
        if cell != self._drop:
            self._drop = cell
            self.update()
        if cell is not None:
            if clip_from_mime(e.mimeData()) and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                e.setDropAction(Qt.DropAction.CopyAction)
                e.accept()
            else:
                e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, _):
        self._drop = None
        self.update()

    def dropEvent(self, e):
        self._drop = None
        cell = self.cell_at(e.position().toPoint())
        if cell is None:
            return
        row, col = cell
        layer = self.rows()[row]
        deck = self.panel.session.layers
        ids = media_ids_from_mime(e.mimeData())
        src = clip_from_mime(e.mimeData())
        if ids:
            for i, mid in enumerate(ids):
                layer.set_clip(col + i, Clip(mid))
            deck.select_clip(layer.uid, col)
            e.acceptProposedAction()
        elif src:
            copy = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            deck.move_clip(src[0], src[1], layer.uid, col, copy=copy)
            deck.select_clip(layer.uid, col)
            e.setDropAction(Qt.DropAction.CopyAction if copy else Qt.DropAction.MoveAction)
            e.accept()
        self.update()


# ----------------------------------------------------------------------------- column header
class ColumnHeader(QWidget):
    def __init__(self, panel: "ClipGridPanel"):
        super().__init__()
        self.panel = panel
        self.offset = 0
        self.setFixedHeight(COLHEAD_H)
        self.setMouseTracking(True)
        self._hover = None

    def column_at(self, x: float) -> int | None:
        p = self.panel
        col = int((x + self.offset) // (p.cell_w + GAP))
        return col if 0 <= col < len(p.session.layers.columns) else None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        panel = self.panel
        deck = panel.session.layers
        xf = panel.session.crossfader
        f = QFont(p.font())
        f.setPointSizeF(8)
        p.setFont(f)
        for col, name in enumerate(deck.columns):
            x = col * (panel.cell_w + GAP) - self.offset
            if x > self.width() or x + panel.cell_w < 0:
                continue
            r = QRectF(x, 2, panel.cell_w, COLHEAD_H - 4)
            active = deck.active_column == col
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT_DIM if active else (theme.BG3 if self._hover == col else theme.BG2)))
            p.drawRoundedRect(r, 3, 3)
            label = name
            if xf.enabled and col == xf.column_a:
                label = "A · " + label
            elif xf.enabled and col == xf.column_b:
                label = "B · " + label
            p.setPen(QColor("white" if active else theme.TEXT))
            text = p.fontMetrics().elidedText("▶ " + label, Qt.TextElideMode.ElideRight, int(r.width()) - 8)
            p.drawText(r.adjusted(6, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        p.end()

    def mouseMoveEvent(self, e):
        col = self.column_at(e.position().x())
        if col != self._hover:
            self._hover = col
            self.update()

    def leaveEvent(self, _):
        self._hover = None
        self.update()

    def mousePressEvent(self, e):
        col = self.column_at(e.position().x())
        if col is None:
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self.panel.session.layers.launch_column(col)
        elif e.button() == Qt.MouseButton.RightButton:
            self.panel.column_menu(col, e.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, e):
        col = self.column_at(e.position().x())
        if col is not None:
            self.panel.rename_column(col)


# ----------------------------------------------------------------------------- panel
class ClipGridPanel(QWidget):
    clip_selected = Signal()

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.cell_w = 120
        self.cell_h = MIN_CELL_H
        self._headers: dict[str, LayerHeader] = {}
        self._previews: dict[str, tuple[int, object]] = {}   # clip uid -> (frame serial, QImage)
        self._fx_thumbs: dict[str, tuple[tuple, QImage]] = {}  # clip uid -> (key, effect thumbnail)
        self._fx_bases: dict[str, QImage] = {}     # fallback source still per clip (no library thumb)
        self._fx_pending: dict[str, None] = {}     # ordered set of clip uids to (re)render
        self._fx_timer = QTimer(self)
        self._fx_timer.setSingleShot(True)
        self._fx_timer.setInterval(120)            # debounce while sliders are dragged
        self._fx_timer.timeout.connect(self._render_fx_thumbnails)
        self._clipboard: dict | None = None
        self._tick = 0
        deck = self.session.layers

        tb = Toolbar()
        add_layer = QPushButton(icon("plus"), " Layer")
        add_layer.setToolTip("Add a layer (Ctrl+L)")
        add_layer.clicked.connect(lambda: deck.add_layer())
        add_col = QPushButton(icon("plus"), " Column")
        add_col.setToolTip("Add a column")
        add_col.clicked.connect(lambda: deck.add_column())
        tb.add(add_layer)
        tb.add(add_col)
        up = tb.add(tool_button("up", "Move selected layer up"))
        up.clicked.connect(lambda: self._move_current(+1))
        down = tb.add(tool_button("down", "Move selected layer down"))
        down.clicked.connect(lambda: self._move_current(-1))
        tb.add(QLabel("  Transition"))
        self.transition = QComboBox()
        self.transition.addItems(TRANSITIONS)
        self.transition.setToolTip("Default transition for layers set to “Global”")
        self.transition.currentTextChanged.connect(lambda t: deck.set_transition(kind=t))
        tb.add(self.transition)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(0.0, 10.0)
        self.duration.setDecimals(2)
        self.duration.setSingleStep(0.1)
        self.duration.setSuffix(" s")
        self.duration.setToolTip("Transition duration (0 = cut)")
        self.duration.setKeyboardTracking(False)
        self.duration.valueChanged.connect(lambda v: deck.set_transition(duration=v))
        tb.add(self.duration)
        clear = QPushButton(icon("close"), " Clear All")
        clear.setToolTip("Stop all clips")
        clear.clicked.connect(deck.clear_all)
        tb.add(clear)
        tb.add_stretch()
        play_all = tb.add(tool_button("play", "Play all layers"))
        play_all.clicked.connect(lambda: services.playback.set_all_playing(True))
        pause_all = tb.add(tool_button("pause", "Pause all layers"))
        pause_all.clicked.connect(lambda: services.playback.set_all_playing(False))
        sync = QPushButton(icon("restart"), " Sync")
        sync.setToolTip("Restart all playing clips at the same moment (Ctrl+R)")
        sync.clicked.connect(services.playback.restart_all)
        tb.add(sync)
        size = QSlider(Qt.Orientation.Horizontal)
        size.setRange(80, 240)
        size.setValue(self.cell_w)
        size.setFixedWidth(70)
        size.setToolTip("Clip size")
        size.valueChanged.connect(self.set_cell_width)
        tb.add(size)

        # grid layout: [corner][column header] / [layer headers][cells]
        self.canvas = GridCanvas(self)
        self.grid_area = QScrollArea()
        self.grid_area.setWidget(self.canvas)
        self.grid_area.setWidgetResizable(False)
        self.grid_area.setFrameShape(QFrame.Shape.NoFrame)
        self.headers_box = QWidget()
        self.headers_layout = QVBoxLayout(self.headers_box)
        self.headers_layout.setContentsMargins(0, 0, 0, 0)
        self.headers_layout.setSpacing(GAP)
        self.headers_area = QScrollArea()
        self.headers_area.setWidget(self.headers_box)
        self.headers_area.setWidgetResizable(True)
        self.headers_area.setFrameShape(QFrame.Shape.NoFrame)
        self.headers_area.setFixedWidth(HEADER_W + 2)
        self.headers_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.headers_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.colhead = ColumnHeader(self)
        corner = QLabel("  Layers  ·  click a column to launch it")
        corner.setObjectName("dim")
        corner.setFixedWidth(HEADER_W + 2)
        self.hint = QLabel("Drop media from the library onto a cell to create clips.\n"
                           "Click a clip to launch it (click it again to stop it), click a column header to launch the column.")
        self.hint.setObjectName("dim")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)

        top = QHBoxLayout()
        top.setContentsMargins(0, 2, 0, 0)
        top.setSpacing(0)
        top.addWidget(corner)
        top.addWidget(self.colhead, 1)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.headers_area)
        body.addWidget(self.grid_area, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addLayout(top)
        lay.addLayout(body, 1)
        lay.addWidget(self.hint)

        self.grid_area.verticalScrollBar().valueChanged.connect(self.headers_area.verticalScrollBar().setValue)
        self.headers_area.verticalScrollBar().valueChanged.connect(self.grid_area.verticalScrollBar().setValue)
        self.grid_area.horizontalScrollBar().valueChanged.connect(self._hscroll)

        deck.order_changed.connect(self._rebuild)
        deck.current_changed.connect(lambda _: self._on_selection())
        deck.selection_changed.connect(self._on_selection)
        deck.columns_changed.connect(self._layout_changed)
        deck.grid_changed.connect(self.canvas.update)
        deck.grid_changed.connect(self.colhead.update)
        deck.grid_changed.connect(self._update_hint)
        deck.settings_changed.connect(self._sync_settings)
        deck.layer_added.connect(lambda l: (l.clips_changed.connect(self.canvas.update),
                                            l.active_changed.connect(self.canvas.update)))
        self.session.crossfader.changed.connect(lambda _: (self.canvas.update(), self.colhead.update()))
        services.thumbnails.thumbnails_ready.connect(lambda _: self.canvas.update())
        self.session.media.item_removed.connect(lambda _: self.canvas.update())
        for layer in deck:
            layer.clips_changed.connect(self.canvas.update)
            layer.active_changed.connect(self.canvas.update)
        ui_clock().tick.connect(self._on_timer)          # live previews ~8 Hz, in step with the views
        self._rebuild()
        self._sync_settings()

    # --- layout ---------------------------------------------------------------
    def set_cell_width(self, w: int):
        self.cell_w = int(w)
        self.cell_h = max(MIN_CELL_H, int(w * 9 / 16) + 18)
        for h in self._headers.values():
            h.setFixedHeight(self.cell_h)
        self._layout_changed()

    def _layout_changed(self):
        self.canvas.update_size()
        self.colhead.update()

    def _hscroll(self, v):
        self.colhead.offset = v
        self.colhead.update()

    def _rebuild(self):
        layers = self.session.layers.layers
        alive = {l.uid for l in layers}
        for uid in [u for u in self._headers if u not in alive]:
            self._headers.pop(uid).deleteLater()
        while self.headers_layout.count():
            self.headers_layout.takeAt(0)
        for layer in reversed(layers):
            h = self._headers.get(layer.uid)
            if h is None:
                h = self._headers[layer.uid] = LayerHeader(layer, self)
                h.setFixedHeight(self.cell_h)
            self.headers_layout.addWidget(h)
        self.headers_layout.addStretch(1)
        self._update_hint()
        self._on_selection()
        self._layout_changed()

    def _update_hint(self):
        layers = self.session.layers.layers
        self.hint.setVisible(not layers or not any(l.clips for l in layers))

    def _sync_settings(self):
        deck = self.session.layers
        self.transition.blockSignals(True)
        self.transition.setCurrentText(deck.transition)
        self.transition.blockSignals(False)
        self.duration.blockSignals(True)
        self.duration.setValue(deck.transition_duration)
        self.duration.blockSignals(False)

    def _on_selection(self):
        cur = self.session.layers.current
        for uid, h in self._headers.items():
            h.set_selected(cur is not None and uid == cur.uid)
        self.canvas.update()
        self.clip_selected.emit()

    def _move_current(self, delta: int):
        cur = self.session.layers.current
        if cur:
            self.session.layers.move(cur.uid, self.session.layers.index_of(cur.uid) + delta)

    # --- previews -------------------------------------------------------------
    def clip_image(self, clip: Clip):
        """Effect thumbnail for clips with effects, else live preview for running clips, else the media
        thumbnail."""
        if any(e.enabled and e.definition is not None for e in clip.effects):
            img = self._fx_thumbnail(clip)
            if img is not None:
                return img
        src = self.services.playback.source_for_clip(clip.uid)
        if src is not None:
            frame = src.last_frame()
            if frame is not None:
                cached = self._previews.get(clip.uid)
                if cached is not None and cached[0] == frame.serial:
                    return cached[1]
                if cached is not None and self._tick % 2:     # ~4 fps refresh is plenty
                    return cached[1]
                img = frame_to_qimage(frame, max(96, self.cell_w))
                if img is not None:
                    self._previews[clip.uid] = (frame.serial, img)
                    return img
        cached = self._previews.get(clip.uid)
        if cached is not None:
            return cached[1]
        item = self.session.media.get(clip.media_id)
        if item is None:
            return None
        frames = self.services.thumbnails.frames(item.uid)
        return frames[0] if frames else None

    # --- effect thumbnails ------------------------------------------------------
    @staticmethod
    def _fx_signature(clip: Clip) -> tuple:
        return tuple((e.effect_id, tuple((k, repr(v)) for k, v in sorted(e.values.items())))
                     for e in clip.effects if e.enabled and e.definition is not None)

    def _fx_base(self, clip: Clip) -> QImage | None:
        """Still image the effect thumbnail is rendered from: the library thumbnail (first frame),
        or a snapshot of the running source when the library has none (e.g. a camera)."""
        item = self.session.media.get(clip.media_id)
        if item is not None:
            frames = self.services.thumbnails.frames(item.uid)
            if frames:
                return frames[0]
        base = self._fx_bases.get(clip.uid)
        if base is None:
            src = self.services.playback.source_for_clip(clip.uid)
            frame = src.last_frame() if src is not None else None
            if frame is not None:
                base = frame_to_qimage(frame, 640)
                if base is not None:
                    self._fx_bases[clip.uid] = base
        return base

    def _fx_key(self, clip: Clip, base: QImage) -> tuple:
        return base.cacheKey(), self._fx_signature(clip), self.cell_w

    def _fx_thumbnail(self, clip: Clip) -> QImage | None:
        base = self._fx_base(clip)
        if base is None or base.isNull():
            return None
        cached = self._fx_thumbs.get(clip.uid)
        if cached is not None and cached[0] == self._fx_key(clip, base):
            return cached[1]
        if clip.uid not in self._fx_pending:
            self._fx_pending[clip.uid] = None
            if not self._fx_timer.isActive():
                self._fx_timer.start()
        return cached[1] if cached is not None else None

    def _render_fx_thumbnails(self, budget: int = 4) -> None:
        engine = self.services.engine
        deck = self.session.layers
        done = 0
        while self._fx_pending and done < budget:
            uid = next(iter(self._fx_pending))
            self._fx_pending.pop(uid)
            found = deck.find_clip(uid)
            if found is None:
                continue
            clip = found[0].clips[found[1]]
            base = self._fx_base(clip)
            if base is None or base.isNull():
                continue
            key = self._fx_key(clip, base)
            cached = self._fx_thumbs.get(uid)
            if cached is not None and cached[0] == key:
                continue
            item = self.session.media.get(clip.media_id)
            ws = (item.width, item.height) if item is not None and item.width > 0 and item.height > 0 \
                else (base.width(), base.height())
            ow = int(max(96, self.cell_w) * max(1.0, self.devicePixelRatioF()))
            oh = max(1, int(ow * ws[1] / max(ws[0], 1)))
            img = base.convertToFormat(QImage.Format.Format_RGBA8888)
            w, h = img.width(), img.height()
            arr = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(h, img.bytesPerLine())
            arr = np.ascontiguousarray(arr[:, :w * 4].reshape(h, w, 4))
            out = engine.render_effect_thumbnail(arr, list(clip.effects), ws, (ow, oh))
            done += 1
            if out is None:
                continue
            qimg = QImage(out.data, ow, oh, ow * 4, QImage.Format.Format_RGBA8888).copy()
            self._fx_thumbs[uid] = (key, qimg)
        if self._fx_pending:
            self._fx_timer.start()
        if done:
            self.canvas.update()

    def _on_timer(self, n=0):
        if n % 4:
            return
        self._tick += 1
        if self.isVisible():
            self.canvas.update()
            for h in self._headers.values():
                h.update_position()
        if self._tick % 8 == 0:
            self._update_live_thumbnails()
            alive = {c.uid for _, _, c in self.session.layers.all_clips()}
            for uid in [u for u in self._previews if u not in alive]:
                self._previews.pop(uid)
            for cache in (self._fx_thumbs, self._fx_bases):
                for uid in [u for u in cache if u not in alive]:
                    cache.pop(uid)

    def _update_live_thumbnails(self):
        """Library thumbnails of running cameras / NDI streams."""
        from lumina.inputs.live import HUB
        for key in HUB.running():
            cap = HUB.capture(key)
            frame = cap.latest() if cap else None
            if frame is None:
                continue
            kind, device = key.split(":", 1)
            item = self.session.media.find_live(kind, device)
            if item is not None:
                img = frame_to_qimage(frame, 192)
                if img is not None:
                    self.services.thumbnails.set_live(item.uid, img)
                    if (item.width, item.height) != (frame.width, frame.height):
                        self.session.media.update_item(item.uid, width=frame.width, height=frame.height)

    # --- clip operations ----------------------------------------------------------
    def cell_menu(self, layer: Layer, col: int, global_pos):
        clip = layer.clip_at(col)
        deck = self.session.layers
        menu = QMenu(self)
        if clip is not None:
            menu.addAction("Launch", lambda: layer.trigger(col))
            menu.addAction("Rename…", lambda: self.rename_clip(layer, col))
            menu.addSeparator()
            menu.addAction("Copy\tCtrl+C", lambda: self.copy_clip(layer, col))
        if self._clipboard is not None:
            menu.addAction("Paste\tCtrl+V", lambda: self.paste_clip(layer, col))
        if clip is not None:
            menu.addAction("Duplicate\tCtrl+D", lambda: deck.duplicate_clip(layer.uid, col))
            menu.addAction("Reset transform", clip.reset_transform)
            menu.addAction("MIDI / OSC Learn: launch this clip",
                           lambda: self.services.control.start_learn(f"layer:{layer.uid}:launch:{col}"))
            menu.addSeparator()
            menu.addAction("Delete\tDel", lambda: layer.remove_clip(col))
        else:
            live = menu.addMenu("Insert live input")
            self.parent_window_live_menu(live, layer, col)
        menu.addSeparator()
        xf = self.session.crossfader
        menu.addAction(f"Use column {col + 1} as crossfader A", lambda: xf.set("column_a", col))
        menu.addAction(f"Use column {col + 1} as crossfader B", lambda: xf.set("column_b", col))
        menu.exec(global_pos)
        self.canvas.update()

    def parent_window_live_menu(self, menu: QMenu, layer: Layer, col: int):
        """Fill a menu with cameras / NDI sources; picking one adds it to the library and the cell."""
        from lumina.ui.library_panel import fill_live_input_menu

        def chosen(item):
            layer.set_clip(col, Clip(item.uid))
            self.session.layers.select_clip(layer.uid, col)

        fill_live_input_menu(menu, self.session.media, chosen)

    def rename_clip(self, layer: Layer, col: int):
        clip = layer.clip_at(col)
        if clip is None:
            return
        name, ok = QInputDialog.getText(self, "Rename clip", "Name (empty = media name):",
                                        text=clip.name or clip.display_name(self.session.media))
        if ok:
            clip.set("name", name.strip())
            self.canvas.update()

    def copy_clip(self, layer: Layer, col: int):
        clip = layer.clip_at(col)
        if clip is not None:
            self._clipboard = clip.to_dict()

    def paste_clip(self, layer: Layer, col: int):
        if self._clipboard is None:
            return
        clip = Clip.from_dict(self._clipboard).copy()
        layer.set_clip(col, clip)
        self.session.layers.select_clip(layer.uid, col)

    def column_menu(self, col: int, global_pos):
        deck = self.session.layers
        xf = self.session.crossfader
        menu = QMenu(self)
        menu.addAction("Launch column", lambda: deck.launch_column(col))
        menu.addAction("Rename…", lambda: self.rename_column(col))
        menu.addSeparator()
        menu.addAction("Insert column before", lambda: deck.add_column(col))
        menu.addAction("Insert column after", lambda: deck.add_column(col + 1))
        menu.addAction("Duplicate column", lambda: deck.duplicate_column(col))
        menu.addAction("Remove column", lambda: deck.remove_column(col))
        menu.addSeparator()
        menu.addAction("Set as crossfader A", lambda: xf.set("column_a", col))
        menu.addAction("Set as crossfader B", lambda: xf.set("column_b", col))
        menu.addSeparator()
        menu.addAction("MIDI / OSC Learn: launch column",
                       lambda: self.services.control.start_learn(f"column:{col}:launch"))
        menu.exec(global_pos)

    def rename_column(self, col: int):
        deck = self.session.layers
        name, ok = QInputDialog.getText(self, "Rename column", "Name:", text=deck.columns[col])
        if ok and name.strip():
            deck.rename_column(col, name.strip())

    # --- API used by the main window / library ---------------------------------
    def add_layers_for_media(self, media_ids: list[str]):
        """One new layer per medium, each with a launched clip in column 1."""
        last = None
        for mid in media_ids:
            item = self.session.media.get(mid)
            last = self.session.layers.add_layer(mid, name=item.name if item else None)
        if last:
            self.session.layers.select_clip(last.uid, last.active_column)

    def load_media(self, media_id: str):
        """Library double-click: put the medium into the selected (or next free) cell and launch it."""
        deck = self.session.layers
        layer = deck.current
        if layer is None:
            self.add_layers_for_media([media_id])
            return
        col = deck.selected_column
        if col is None or layer.clip_at(col) is not None:
            col = layer.first_free_column()
        layer.set_clip(col, Clip(media_id))
        layer.trigger(col)
        deck.select_clip(layer.uid, col)

    def duplicate_layer(self, layer: Layer):
        deck = self.session.layers
        new = deck.add_layer(name=f"{layer.name} copy", index=deck.index_of(layer.uid) + 1)
        for prop in Layer.PROPERTIES:
            if prop != "name":
                new.set(prop, getattr(layer, prop))
        for col, clip in layer.clips.items():
            new.set_clip(col, clip.copy())
        if layer.active_column is not None:
            new.trigger(layer.active_column, transition=False)
        deck.set_current(new.uid)
