"""Mapping workspace: tool bar, editor canvas and surface list/properties."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QSplitter, QVBoxLayout, QWidget)

from lumina.core.enums import BLEND_MODES, FIT_LABELS, FIT_MODES
from lumina.mapping.surface import COMPOSITION
from lumina.ui.icons import icon
from lumina.ui.mapping_editor import ELLIPSE, POLYGON, RECT, SELECT, MappingEditor
from lumina.ui.widgets import Toolbar, ValueSlider, section_label, tool_button


class SurfaceProperties(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.session = services.session
        self.mapping = self.session.mapping
        self._uid: str | None = None

        self.name = QLineEdit()
        self.name.editingFinished.connect(lambda: self._set("name", self.name.text().strip() or "Surface", undo=True))
        self.source = QComboBox()
        self.source.setToolTip("Content shown on this surface")
        self.source.activated.connect(lambda i: self._set("source", self.source.itemData(i), undo=True))
        self.fit = QComboBox()
        for m in FIT_MODES:
            self.fit.addItem(FIT_LABELS[m], m)
        self.fit.activated.connect(lambda i: self._set("fit_mode", self.fit.itemData(i), undo=True))
        self.opacity = ValueSlider("Opacity", 0, 1, 1, default=1, decimals=0, suffix=" %", display_scale=100)
        self.opacity.editingStarted.connect(self.mapping.push_undo)
        self.opacity.valueChanged.connect(lambda v: self._set("opacity", v))
        self.blend = QComboBox()
        self.blend.addItems(BLEND_MODES)
        self.blend.activated.connect(lambda i: self._set("blend_mode", BLEND_MODES[i], undo=True))
        self.enabled = QCheckBox("Enabled")
        self.enabled.toggled.connect(lambda v: self._set("enabled", v, undo=True))
        self.info = QLabel()
        self.info.setObjectName("dim")

        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Name", self.name)
        form.addRow("Source", self.source)
        form.addRow("Fit", self.fit)
        form.addRow("", self.opacity)
        form.addRow("Blend", self.blend)
        form.addRow("", self.enabled)
        form.addRow("", self.info)

        self.mapping.current_changed.connect(self._bind)
        self.mapping.surface_changed.connect(lambda uid: uid == self._uid and self._sync())
        layers = self.session.layers
        layers.order_changed.connect(self._fill_sources)
        layers.layer_added.connect(lambda l: l.changed.connect(lambda p: p == "name" and self._fill_sources()))
        self._fill_sources()
        self._bind(self.mapping.current)

    def _fill_sources(self):
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem("Composition (all layers)", COMPOSITION)
        for layer in reversed(self.session.layers.layers):
            self.source.addItem(f"Layer: {layer.name}", layer.uid)
        self.source.blockSignals(False)
        self._sync()

    def _bind(self, surface):
        self._uid = surface.uid if surface else None
        self.setEnabled(surface is not None)
        self._sync()

    def _set(self, prop, value, undo: bool = False):
        s = self.mapping.get(self._uid)
        if s is not None and getattr(s, prop) != value:
            if undo:
                self.mapping.push_undo()
            self.mapping.set_property(self._uid, prop, value)

    def _sync(self):
        s = self.mapping.get(self._uid)
        widgets = (self.name, self.source, self.fit, self.blend, self.enabled, self.opacity)
        for w in widgets:
            w.blockSignals(True)
        if s is not None:
            self.name.setText(s.name)
            idx = self.source.findData(s.source)
            self.source.setCurrentIndex(max(idx, 0))
            self.fit.setCurrentIndex(FIT_MODES.index(s.fit_mode))
            self.blend.setCurrentText(s.blend_mode)
            self.enabled.setChecked(s.enabled)
            self.opacity.setValue(s.opacity)
            warp = "corner pin" if s.warp_linked else "independent warp"
            self.info.setText(f"{s.kind} · {len(s.points)} points · {warp}")
        else:
            self.name.clear()
            self.info.setText("No surface selected")
        for w in widgets:
            w.blockSignals(False)


class SurfaceList(QListWidget):
    def __init__(self, mapping, parent=None):
        super().__init__(parent)
        self.mapping = mapping
        self._updating = False
        mapping.surfaces_changed.connect(self.rebuild)
        mapping.surface_changed.connect(self._update_item)
        mapping.current_changed.connect(self._select)
        self.currentItemChanged.connect(self._on_current)
        self.itemChanged.connect(self._on_item_changed)
        self.rebuild()

    def rebuild(self):
        self._updating = True
        self.clear()
        for s in reversed(self.mapping.surfaces):  # topmost first
            item = QListWidgetItem(s.name)
            item.setData(Qt.ItemDataRole.UserRole, s.uid)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if s.enabled else Qt.CheckState.Unchecked)
            self.addItem(item)
        self._updating = False
        self._select(self.mapping.current)

    def _find(self, uid):
        for i in range(self.count()):
            if self.item(i).data(Qt.ItemDataRole.UserRole) == uid:
                return self.item(i)
        return None

    def _update_item(self, uid):
        item, s = self._find(uid), self.mapping.get(uid)
        if item is None or s is None:
            return
        self._updating = True
        item.setText(s.name)
        item.setCheckState(Qt.CheckState.Checked if s.enabled else Qt.CheckState.Unchecked)
        self._updating = False

    def _select(self, surface):
        self._updating = True
        item = self._find(surface.uid) if surface else None
        self.setCurrentItem(item) if item else self.clearSelection()
        self._updating = False

    def _on_current(self, item, _):
        if not self._updating and item is not None:
            self.mapping.set_current(item.data(Qt.ItemDataRole.UserRole))

    def _on_item_changed(self, item):
        if self._updating:
            return
        uid = item.data(Qt.ItemDataRole.UserRole)
        s = self.mapping.get(uid)
        if s is None:
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        name = item.text().strip() or s.name
        if enabled != s.enabled or name != s.name:
            self.mapping.push_undo()
            s.enabled, s.name = enabled, name
            self.mapping.notify(uid)


class MappingWorkspace(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        mapping = self.mapping = self.session.mapping

        self.editor = MappingEditor(services.engine, mapping)
        self.editor.media_dropped.connect(self.assign_media)

        # --- toolbar
        tb = Toolbar()
        self.tools = QButtonGroup(self)
        self.tools.setExclusive(True)
        self._tool_buttons = {}
        for tool, ic, tip in ((SELECT, "select", "Select / transform (V)"),
                              (RECT, "rect", "Rectangle — Shift: square (R)"),
                              (ELLIPSE, "ellipse", "Ellipse — Shift: circle (E)"),
                              (POLYGON, "polygon", "Free polygon — click points, double-click to close (P)")):
            b = tool_button(ic, tip, checkable=True, size=26)
            b.clicked.connect(lambda _=False, t=tool: self.editor.set_tool(t))
            self.tools.addButton(b)
            self._tool_buttons[tool] = b
            tb.add(b)
        self._tool_buttons[SELECT].setChecked(True)
        self.editor.tool_changed.connect(lambda t: self._tool_buttons[t].setChecked(True))
        tb.add(QLabel(" "))
        self.warp_btn = tool_button("warp", "Edit perspective warp of the selected surface (W)", checkable=True, size=26)
        self.warp_btn.toggled.connect(self.editor.set_warp_mode)
        self.editor.warp_mode_changed.connect(self.warp_btn.setChecked)
        tb.add(self.warp_btn)
        reset = tb.add(tool_button("reset", "Reset warp to the surface bounds", size=26))
        reset.clicked.connect(self._reset_warp)
        tb.add(QLabel(" "))
        dup = tb.add(tool_button("duplicate", "Duplicate surface (Ctrl+D)", size=26))
        dup.clicked.connect(self._duplicate)
        delete = tb.add(tool_button("trash", "Delete surface (Del)", size=26))
        delete.clicked.connect(self._delete)
        tb.add(QLabel(" "))
        undo = tb.add(QPushButton("Undo"))
        undo.setToolTip("Undo mapping change (Ctrl+Z)")
        undo.clicked.connect(mapping.undo)
        redo = tb.add(QPushButton("Redo"))
        redo.setToolTip("Redo (Ctrl+Y)")
        redo.clicked.connect(mapping.redo)
        tb.add_stretch()
        self.enabled = QCheckBox("Mapping active")
        self.enabled.setToolTip("Off: the output shows the full composition without surfaces")
        self.enabled.setChecked(mapping.enabled)
        self.enabled.toggled.connect(mapping.set_enabled)
        self.test = QCheckBox("Test pattern")
        self.test.setToolTip("Show an alignment grid on every surface instead of content")
        self.test.setChecked(mapping.test_pattern)
        self.test.toggled.connect(mapping.set_test_pattern)
        tb.add(self.enabled)
        tb.add(self.test)
        mapping.settings_changed.connect(self._sync_settings)

        # --- side panel
        side = QWidget()
        side.setMinimumWidth(230)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 8, 8, 8)
        sl.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(section_label("Surfaces"))
        head.addStretch(1)
        up = tool_button("up", "Move surface up (drawn later = on top)")
        up.clicked.connect(lambda: self._move(+1))
        down = tool_button("down", "Move surface down")
        down.clicked.connect(lambda: self._move(-1))
        head.addWidget(up)
        head.addWidget(down)
        sl.addLayout(head)
        self.list = SurfaceList(mapping)
        sl.addWidget(self.list, 1)
        sl.addWidget(section_label("Surface"))
        self.props = SurfaceProperties(services)
        sl.addWidget(self.props)
        hint = QLabel("Tip: drag media from the library onto a surface to give it its own layer.")
        hint.setWordWrap(True)
        hint.setObjectName("dim")
        sl.addWidget(hint)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.editor)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([900, 260])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(split, 1)

    def _sync_settings(self):
        for w, v in ((self.enabled, self.mapping.enabled), (self.test, self.mapping.test_pattern)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)

    def _reset_warp(self):
        s = self.mapping.current
        if s is not None and not s.warp_linked:
            self.mapping.push_undo()
            s.reset_warp()
            self.mapping.notify(s.uid)

    def _duplicate(self):
        s = self.mapping.current
        if s is not None:
            self.mapping.push_undo()
            self.mapping.duplicate(s.uid)

    def _delete(self):
        s = self.mapping.current
        if s is not None:
            self.mapping.push_undo()
            self.mapping.remove(s.uid)

    def _move(self, delta):
        s = self.mapping.current
        if s is not None:
            self.mapping.push_undo()
            self.mapping.move(s.uid, delta)

    def assign_media(self, surface_uid: str, media_id: str) -> None:
        """Give a surface its own content: a new layer with the media (hidden in the composition)."""
        s = self.mapping.get(surface_uid)
        item = self.session.media.get(media_id)
        if s is None or item is None:
            return
        layer = self.session.layers.add_layer(media_id, name=f"{s.name}: {item.name}")
        layer.set("visible", False)  # only used by the surface; toggle the eye to mix it in too
        if layer.active_clip is not None:
            layer.active_clip.set("fit_mode", "stretch")   # fill the whole surface
        self.mapping.push_undo()
        self.mapping.set_property(surface_uid, "source", layer.uid)
        self.session.layers.set_current(layer.uid)
