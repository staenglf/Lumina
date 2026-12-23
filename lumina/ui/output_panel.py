"""Output panel: display list, target selection and projector window control."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLabel, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QHBoxLayout, QVBoxLayout, QWidget)

from lumina.core import performance as perf
from lumina.render.views import TextureView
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
        self.comp_preset = QComboBox()
        self.comp_preset.setToolTip("Composition size. Effects run on every pixel of it: match it to your "
                                    "sources (a 1280×720 camera gains nothing from 1920×1080).")
        self.comp_preset.addItem("Preset…", None)
        for w, h in perf.COMPOSITION_PRESETS:
            self.comp_preset.addItem(f"{w}×{h}", (w, h))
        self.comp_preset.addItem("Match source (selected clip)", "source")
        self.comp_preset.activated.connect(self._comp_preset)

        # performance (app-wide, stored in the user settings)
        self.render_rate = QComboBox()
        for fps in perf.RENDER_RATES:
            self.render_rate.addItem(f"{fps} fps" + (" (default)" if fps == perf.DEFAULT_RENDER_FPS else ""), fps)
        self.render_rate.setToolTip("How often the composition is rendered. 30 fps matches most cameras and "
                                    "halves the GPU load against 60. Trails and delays look the same at "
                                    "every rate.")
        self.render_rate.activated.connect(lambda i: self.apply_render_fps(self.render_rate.itemData(i)))
        self.preview_rate = QComboBox()
        for hz in perf.PREVIEW_RATES:
            self.preview_rate.addItem(f"{hz} Hz" + (" (default)" if hz == perf.DEFAULT_PREVIEW_HZ else ""), hz)
        self.preview_rate.setToolTip("Maximum refresh of the preview views in this window. The projector "
                                     "output always shows every rendered frame.")
        self.preview_rate.activated.connect(lambda i: self.apply_preview_hz(self.preview_rate.itemData(i)))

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
        form.addRow("", self.comp_preset)
        lay.addLayout(form)
        lay.addWidget(section_label("Performance"))
        perf_form = QFormLayout()
        perf_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        perf_form.addRow("Render rate", self.render_rate)
        perf_form.addRow("Preview refresh", self.preview_rate)
        lay.addLayout(perf_form)
        lay.addWidget(self.toggle)
        lay.addWidget(self.status)
        lay.addStretch(1)

        self.manager.displays_changed.connect(self.refresh)
        self.manager.window_state_changed.connect(lambda _: self.refresh())
        cfg.changed.connect(self.refresh)
        self.session.composition_changed.connect(self.refresh)
        self.refresh()
        # apply the stored performance settings (defaults: 30 fps rendering, 30 Hz previews)
        self.services.engine.set_fps_limit(perf.render_fps())
        TextureView.max_hz = float(perf.preview_hz())
        self._sync_perf()

    def _comp_changed(self):
        self.session.set_composition_size(self.comp_w.value(), self.comp_h.value())

    def _comp_preset(self, index: int) -> None:
        data = self.comp_preset.itemData(index)
        self.comp_preset.setCurrentIndex(0)
        if data == "source":
            size = self.source_size()
            if size is None:
                self.status.setText("Select a clip whose source size is known (start a camera clip once).")
                return
            data = size
        if data:
            self.session.set_composition_size(*data)

    def source_size(self) -> tuple[int, int] | None:
        """Size of the selected clip's medium, else of the first active clip's medium."""
        deck = self.session.layers
        clips = [deck.selected_clip] + [layer.active_clip for layer in deck]
        for clip in clips:
            item = self.session.media.get(clip.media_id) if clip is not None else None
            if item is not None and item.width > 0 and item.height > 0:
                return item.width & ~1, item.height & ~1
        return None

    def apply_render_fps(self, fps: int) -> None:
        perf.set_render_fps(fps)
        self.services.engine.set_fps_limit(fps)
        self._sync_perf()

    def apply_preview_hz(self, hz: int) -> None:
        perf.set_preview_hz(hz)
        TextureView.max_hz = float(hz)
        self._sync_perf()

    def _sync_perf(self) -> None:
        for combo, value in ((self.render_rate, perf.render_fps()), (self.preview_rate, perf.preview_hz())):
            combo.setCurrentIndex(max(0, combo.findData(value)))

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
