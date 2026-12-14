"""Output panel: display list, target selection and projector window control."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLabel, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QHBoxLayout, QVBoxLayout, QWidget)

from lumina.ui import theme
from lumina.ui.icons import icon
from lumina.ui.widgets import section_label


class OutputPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.manager = services.output
        cfg = self.session.output

        self.displays = QListWidget()
        self.displays.setMaximumHeight(90)
        self.displays.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.target = QComboBox()
        self.target.activated.connect(lambda i: cfg.update(screen_name=self.target.itemData(i)))
        self.fullscreen = QCheckBox("Fullscreen")
        self.fullscreen.toggled.connect(lambda v: cfg.update(fullscreen=v))
        self.toggle = QPushButton(icon("output"), " Open Output")
        self.toggle.setObjectName("primary")
        self.toggle.setCheckable(True)
        self.toggle.setToolTip("Open / close the projector output (Ctrl+Shift+O). Esc in the output closes it.")
        self.toggle.toggled.connect(self.manager.set_active)
        self.status = QLabel()
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)

        self.comp_w = QSpinBox()
        self.comp_h = QSpinBox()
        for sb in (self.comp_w, self.comp_h):
            sb.setRange(16, 8192)
            sb.setSingleStep(2)
            sb.setKeyboardTracking(False)
            sb.valueChanged.connect(self._comp_changed)
        comp_row = QHBoxLayout()
        comp_row.addWidget(self.comp_w)
        comp_row.addWidget(QLabel("×"))
        comp_row.addWidget(self.comp_h)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addWidget(section_label("Detected displays"))
        lay.addWidget(self.displays)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Output to", self.target)
        form.addRow("", self.fullscreen)
        form.addRow("Composition", comp_row)
        lay.addLayout(form)
        lay.addWidget(self.toggle)
        lay.addWidget(self.status)
        lay.addStretch(1)

        self.manager.displays_changed.connect(self.refresh)
        self.manager.window_state_changed.connect(lambda _: self.refresh())
        cfg.changed.connect(self.refresh)
        self.session.composition_changed.connect(self.refresh)
        self.refresh()

    def _comp_changed(self):
        self.session.set_composition_size(self.comp_w.value(), self.comp_h.value())

    def refresh(self):
        cfg = self.session.output
        displays = self.manager.displays()
        target = self.manager.target_info()
        self.displays.clear()
        for d in displays:
            item = QListWidgetItem(d.describe())
            if d.name == target.name:
                item.setForeground(Qt.GlobalColor.white)
                item.setText("▶ " + d.describe())
            self.displays.addItem(item)
        self.target.blockSignals(True)
        self.target.clear()
        self.target.addItem("Auto (secondary display if present)", "")
        for d in displays:
            self.target.addItem(d.describe(), d.name)
        idx = self.target.findData(cfg.screen_name)
        self.target.setCurrentIndex(max(idx, 0))
        self.target.blockSignals(False)
        for w, v in ((self.fullscreen, cfg.fullscreen), (self.toggle, cfg.active)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        self.toggle.setText(" Close Output" if cfg.active else " Open Output")
        w, h = target.pixel_size
        warn = ""
        if len(displays) == 1:
            warn = ("\nOnly one display detected — fullscreen output will cover this window "
                    "(press Esc in the output to close it). Use windowed mode for testing.")
        self.status.setText(f"Output canvas: {w}×{h} px on {target.label}{warn}")
        cw, ch = self.session.composition_size
        for sb, v in ((self.comp_w, cw), (self.comp_h, ch)):
            sb.blockSignals(True)
            sb.setValue(v)
            sb.blockSignals(False)
