"""Mixer panel: one strip per layer with transport, opacity, blend mode and volume."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from lumina.core.enums import BLEND_MODES
from lumina.layers.layer import Layer
from lumina.ui import theme
from lumina.ui.icons import icon
from lumina.ui.library_panel import media_ids_from_mime
from lumina.ui.widgets import PositionBar, Toolbar, ValueSlider, tool_button

STRIP_HEIGHT = 46


class LayerStrip(QFrame):
    clicked = Signal(str)

    def __init__(self, layer: Layer, panel: "LayersPanel"):
        super().__init__()
        self.layer = layer
        self.panel = panel
        self.setObjectName("strip")
        self.setFixedHeight(STRIP_HEIGHT)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

        self.thumb = QLabel()
        self.thumb.setFixedSize(64, 36)
        self.thumb.setStyleSheet(f"background: #0a0a0b; border-radius: 2px;")
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.name = QLabel(layer.name)
        self.name.setObjectName("title")
        self.name.setFixedWidth(96)
        self.media_label = QLabel()
        self.media_label.setObjectName("dim")
        self.media_label.setFixedWidth(96)
        name_box = QVBoxLayout()
        name_box.setSpacing(0)
        name_box.addWidget(self.name)
        name_box.addWidget(self.media_label)

        self.btn_visible = tool_button("eye", "Visible in composition", checkable=True)
        self.btn_play = tool_button("play", "Play / Pause (Space)", checkable=True)
        self.btn_restart = tool_button("restart", "Restart from beginning")
        self.btn_loop = tool_button("loop", "Loop", checkable=True)
        self.btn_mute = tool_button("speaker", "Mute", checkable=True)

        self.opacity = ValueSlider("Opacity", 0, 1, layer.opacity, default=1.0, decimals=0, suffix=" %",
                                   display_scale=100)
        self.opacity.setMinimumWidth(96)
        self.opacity.setMaximumWidth(220)
        self.blend = QComboBox()
        self.blend.addItems(BLEND_MODES)
        self.blend.setFixedWidth(92)
        self.blend.setToolTip("Blend mode")
        self.volume = ValueSlider("Vol", 0, 1, layer.volume, default=1.0, decimals=0, suffix=" %", display_scale=100)
        self.volume.setMinimumWidth(66)
        self.volume.setMaximumWidth(140)

        self.position = PositionBar()
        self.time_label = QLabel("")
        self.time_label.setObjectName("dim")
        self.time_label.setFixedWidth(62)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        pos_box = QVBoxLayout()
        pos_box.setSpacing(3)
        pos_box.addStretch(1)
        pos_box.addWidget(self.position)
        pos_box.addStretch(1)

        self.btn_remove = tool_button("close", "Remove layer")

        row = QHBoxLayout(self)
        row.setContentsMargins(5, 4, 6, 4)
        row.setSpacing(4)
        row.addWidget(self.thumb)
        row.addLayout(name_box)
        for b in (self.btn_visible, self.btn_play, self.btn_restart, self.btn_loop, self.btn_mute):
            row.addWidget(b)
        row.addWidget(self.opacity, 2)
        row.addWidget(self.blend)
        row.addWidget(self.volume, 1)
        row.addLayout(pos_box, 4)
        row.addWidget(self.time_label)
        row.addWidget(self.btn_remove)

        self.btn_visible.toggled.connect(lambda v: layer.set("visible", v))
        self.btn_play.toggled.connect(lambda v: layer.set("playing", v))
        self.btn_restart.clicked.connect(lambda: panel.services.playback.restart(layer.uid))
        self.btn_loop.toggled.connect(lambda v: layer.set("loop", v))
        self.btn_mute.toggled.connect(lambda v: layer.set("muted", v))
        self.opacity.valueChanged.connect(lambda v: layer.set("opacity", v))
        self.volume.valueChanged.connect(lambda v: layer.set("volume", v))
        self.blend.currentTextChanged.connect(lambda t: layer.set("blend_mode", t))
        self.position.seekRequested.connect(self._seek)
        self.btn_remove.clicked.connect(lambda: panel.session.layers.remove(layer.uid))
        layer.changed.connect(self._sync)
        self._sync()

    # --- model -> view -----------------------------------------------------
    def _sync(self, prop: str | None = None):
        l = self.layer
        for w, v in ((self.btn_visible, l.visible), (self.btn_play, l.playing), (self.btn_loop, l.loop),
                     (self.btn_mute, l.muted)):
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
        if prop in (None, "media_id"):
            self.refresh_media()

    def refresh_media(self):
        item = self.panel.session.media.get(self.layer.media_id)
        self.media_label.setText(item.name if item else "empty — drop media")
        self.media_label.setToolTip(item.path if item else "")
        img = self.panel.services.thumbnails.first(item.uid) if item else None
        if img is not None:
            pm = QPixmap.fromImage(img).scaled(QSize(64, 36), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            self.thumb.setPixmap(pm)
        else:
            self.thumb.clear()
        has_audio = bool(item and item.has_audio)
        self.btn_mute.setEnabled(has_audio)
        self.volume.setEnabled(has_audio)

    def set_selected(self, selected: bool):
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def update_position(self):
        src = self.panel.services.playback.source_for(self.layer.uid)
        if src is None or src.duration <= 0:
            self.position.set_fraction(0, active=False)
            self.time_label.setText("still" if src is not None else "")
            return
        pos, dur = src.position(), src.duration
        self.position.set_fraction(pos / dur)
        self.time_label.setText(f"{pos:.1f}/{dur:.1f}s")

    def _seek(self, fraction: float):
        src = self.panel.services.playback.source_for(self.layer.uid)
        if src is not None and src.duration > 0:
            src.seek(fraction * src.duration)

    # --- interaction ---------------------------------------------------------
    def mousePressEvent(self, e):
        self.clicked.emit(self.layer.uid)
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.rename()

    def rename(self):
        name, ok = QInputDialog.getText(self, "Rename layer", "Name:", text=self.layer.name)
        if ok and name.strip():
            self.layer.set("name", name.strip())

    def dragEnterEvent(self, e):
        if media_ids_from_mime(e.mimeData()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        ids = media_ids_from_mime(e.mimeData())
        if ids:
            self.layer.set("media_id", ids[0])
            self.clicked.emit(self.layer.uid)
            e.acceptProposedAction()

    def _menu(self, pos):
        stack = self.panel.session.layers
        menu = QMenu(self)
        menu.addAction("Rename…", self.rename)
        menu.addAction("Move up", lambda: stack.move(self.layer.uid, stack.index_of(self.layer.uid) + 1))
        menu.addAction("Move down", lambda: stack.move(self.layer.uid, stack.index_of(self.layer.uid) - 1))
        menu.addAction("Duplicate", lambda: self.panel.duplicate(self.layer))
        menu.addAction("Clear media", lambda: self.layer.set("media_id", None))
        menu.addSeparator()
        menu.addAction("Remove", lambda: stack.remove(self.layer.uid))
        menu.exec(self.mapToGlobal(pos))


class _StripContainer(QWidget):
    media_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):
        if media_ids_from_mime(e.mimeData()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        ids = media_ids_from_mime(e.mimeData())
        if ids:
            self.media_dropped.emit(ids)
            e.acceptProposedAction()


class LayersPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self._strips: dict[str, LayerStrip] = {}

        tb = Toolbar()
        add = QPushButton(icon("plus"), " Layer")
        add.setToolTip("Add an empty layer")
        add.clicked.connect(lambda: self.session.layers.add_layer())
        tb.add(add)
        up = tb.add(tool_button("up", "Move selected layer up"))
        up.clicked.connect(lambda: self._move_current(+1))
        down = tb.add(tool_button("down", "Move selected layer down"))
        down.clicked.connect(lambda: self._move_current(-1))
        tb.add_stretch()
        play_all = QPushButton(icon("play"), " All")
        play_all.setToolTip("Play all layers")
        play_all.clicked.connect(lambda: services.playback.set_all_playing(True))
        pause_all = QPushButton(icon("pause"), " All")
        pause_all.setToolTip("Pause all layers")
        pause_all.clicked.connect(lambda: services.playback.set_all_playing(False))
        sync = QPushButton(icon("restart"), " Sync")
        sync.setToolTip("Restart all layers at the same time")
        sync.clicked.connect(services.playback.restart_all)
        for b in (play_all, pause_all, sync):
            tb.add(b)

        self.container = _StripContainer()
        self.container.media_dropped.connect(self.add_layers_for_media)
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(6, 6, 6, 6)
        self.list_layout.setSpacing(4)
        self.hint = QLabel("Drop media here or double-click a library item to create layers")
        self.hint.setObjectName("dim")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.list_layout.addWidget(self.hint)
        self.list_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.container)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(scroll, 1)

        layers = self.session.layers
        layers.order_changed.connect(self._rebuild)
        layers.current_changed.connect(self._on_current)
        services.thumbnails.thumbnails_ready.connect(self._on_thumbs)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._update_positions)
        self._timer.start()
        self._rebuild()

    def _rebuild(self):
        layers = self.session.layers.layers
        alive = {l.uid for l in layers}
        for uid in [u for u in self._strips if u not in alive]:
            self._strips.pop(uid).deleteLater()
        while self.list_layout.count():
            self.list_layout.takeAt(0)
        for layer in reversed(layers):   # top layer first, like a stack
            strip = self._strips.get(layer.uid)
            if strip is None:
                strip = LayerStrip(layer, self)
                strip.clicked.connect(self.session.layers.set_current)
                self._strips[layer.uid] = strip
            self.list_layout.addWidget(strip)
        self.hint.setVisible(not layers)
        self.list_layout.addWidget(self.hint)
        self.list_layout.addStretch(1)
        self._on_current(self.session.layers.current)

    def _on_current(self, layer):
        for uid, strip in self._strips.items():
            strip.set_selected(layer is not None and uid == layer.uid)

    def _on_thumbs(self, media_id: str):
        for strip in self._strips.values():
            if strip.layer.media_id == media_id:
                strip.refresh_media()

    def _update_positions(self):
        if self.isVisible():
            for strip in self._strips.values():
                strip.update_position()

    def _move_current(self, delta: int):
        cur = self.session.layers.current
        if cur:
            self.session.layers.move(cur.uid, self.session.layers.index_of(cur.uid) + delta)

    def add_layers_for_media(self, media_ids: list[str]):
        last = None
        for mid in media_ids:
            item = self.session.media.get(mid)
            last = self.session.layers.add_layer(mid, name=item.name if item else None)
        if last:
            self.session.layers.set_current(last.uid)

    def duplicate(self, layer: Layer):
        data = layer.to_dict()
        new = self.session.layers.add_layer(layer.media_id, name=f"{layer.name} copy",
                                            index=self.session.layers.index_of(layer.uid) + 1)
        for prop in Layer.PROPERTIES:
            if prop not in ("name", "media_id"):
                new.set(prop, data[prop])
        new.set_effects([e.clone() for e in layer.effects])
        self.session.layers.set_current(new.uid)
