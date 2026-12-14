"""Panels for tempo/crossfader, audio analysis, MIDI/OSC, modulation, NDI output and recording."""

from __future__ import annotations

import os
import subprocess
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QScrollArea, QSlider, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from lumina.capture.recorder import FORMATS, H264_ENCODERS, QUALITIES, encoder_works
from lumina.control.manager import MODES as MAP_MODES
from lumina.control.manager import describe_key
from lumina.control.targets import global_targets, resolve
from lumina.mixing.crossfader import CURVES
from lumina.modulation.model import MODES, Modulator
from lumina.modulation.sources import AUDIO_SOURCES, BEAT_SOURCES, LFO_SOURCES, SYNCED, source_label
from lumina.sync.clock import DIVISIONS
from lumina.ui import theme
from lumina.ui.icons import icon
from lumina.ui.widgets import ValueSlider, section_label, tool_button, ui_clock


def target_label(session, address: str) -> str:
    t = resolve(session, address)
    return t.label if t is not None else f"(missing) {address}"


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area


# ============================================================================ transport
class BeatLamps(QWidget):
    def __init__(self, clock, parent=None):
        super().__init__(parent)
        self.clock = clock
        self.setFixedSize(64, 16)
        self._beat = -1
        ui_clock().tick.connect(self._tick)

    def _tick(self, _n=0):
        b = int(self.clock.beat(time.perf_counter()) * 4)          # quarter-beat resolution
        if b != self._beat:
            self._beat = b
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        beat = self.clock.beat(time.perf_counter())
        n = max(1, self.clock.beats_per_bar)
        cur = int(beat) % n
        frac = beat % 1.0
        w = (self.width() - 2) / n
        for i in range(n):
            on = i == cur
            c = QColor(theme.ACCENT if i else theme.WARN) if on else QColor(theme.BG3)
            if on:
                c.setAlphaF(1.0 - 0.6 * frac)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(1 + i * w + 1, 3, w - 2, 10), 2, 2)
        p.end()


class TransportBar(QWidget):
    """BPM, tap tempo, beat display, A/B crossfader."""

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        s = services.session
        clock, xf = s.clock, s.crossfader
        self.bpm = QDoubleSpinBox()
        self.bpm.setRange(20.0, 300.0)
        self.bpm.setDecimals(1)
        self.bpm.setKeyboardTracking(False)
        self.bpm.setFixedWidth(76)
        self.bpm.setToolTip("Tempo (BPM) of the global clock")
        self.bpm.valueChanged.connect(lambda v: clock.set_bpm(v))
        tap = QPushButton("Tap")
        tap.setToolTip("Tap tempo (Ctrl+Space). Tap 4+ times on the beat.")
        tap.clicked.connect(lambda: clock.tap())
        tap.setFixedWidth(44)
        half = QPushButton("÷2")
        half.setFixedWidth(30)
        half.clicked.connect(lambda: clock.set_bpm(clock.bpm / 2))
        double = QPushButton("×2")
        double.setFixedWidth(30)
        double.clicked.connect(lambda: clock.set_bpm(clock.bpm * 2))
        resync = QPushButton("Sync")
        resync.setToolTip("Restart the bar now (beat 1)")
        resync.setFixedWidth(44)
        resync.clicked.connect(lambda: clock.resync())
        self.lamps = BeatLamps(clock)

        self.xf_on = QCheckBox("A/B")
        self.xf_on.setToolTip("Crossfader: mix column A against column B")
        self.xf_on.toggled.connect(lambda v: xf.set("enabled", v))
        self.col_a = QComboBox()
        self.col_b = QComboBox()
        for c in (self.col_a, self.col_b):
            c.setFixedWidth(96)
        self.col_a.activated.connect(lambda i: xf.set("column_a", i))
        self.col_b.activated.connect(lambda i: xf.set("column_b", i))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setFixedWidth(200)
        self.slider.setToolTip("Crossfader (right-click: MIDI/OSC learn, modulate)")
        self.slider.valueChanged.connect(lambda v: xf.set("position", v / 1000.0))
        self.slider.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.slider.customContextMenuRequested.connect(self._slider_menu)
        self.curve = QComboBox()
        self.curve.addItems(CURVES)
        self.curve.setToolTip("Crossfader curve")
        self.curve.currentTextChanged.connect(lambda t: xf.set("curve", t))

        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(4)
        lay.addWidget(QLabel("BPM"))
        for w in (self.bpm, tap, half, double, resync, self.lamps):
            lay.addWidget(w)
        lay.addSpacing(18)
        lay.addWidget(self.xf_on)
        lay.addWidget(QLabel("A"))
        lay.addWidget(self.col_a)
        lay.addWidget(self.slider)
        lay.addWidget(self.col_b)
        lay.addWidget(QLabel("B"))
        lay.addWidget(self.curve)
        lay.addStretch(1)

        clock.changed.connect(self._sync)
        xf.changed.connect(lambda _: self._sync())
        s.layers.columns_changed.connect(self._sync)
        self._sync()

    def _slider_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        hook = ValueSlider.context_hook
        if hook is not None:
            dummy = type("Addr", (), {"address": "global:crossfader"})()
            hook(menu, dummy)
        menu.exec(self.slider.mapToGlobal(pos))

    def _sync(self):
        s = self.services.session
        xf = s.crossfader
        self.bpm.blockSignals(True)
        self.bpm.setValue(s.clock.bpm)
        self.bpm.blockSignals(False)
        cols = s.layers.columns
        for combo, idx in ((self.col_a, xf.column_a), (self.col_b, xf.column_b)):
            combo.blockSignals(True)
            combo.clear()
            combo.addItems([f"{i + 1}: {n}" for i, n in enumerate(cols)])
            combo.setCurrentIndex(min(idx, len(cols) - 1))
            combo.blockSignals(False)
        for w, v in ((self.xf_on, xf.enabled),):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(xf.position * 1000)))
        self.slider.blockSignals(False)
        self.curve.blockSignals(True)
        self.curve.setCurrentText(xf.curve)
        self.curve.blockSignals(False)


# ============================================================================ audio
class LevelMeters(QWidget):
    BANDS = (("bass", "Bass"), ("mid", "Mids"), ("high", "Highs"), ("volume", "Vol"), ("beat", "Beat"))

    def __init__(self, analyzer, parent=None):
        super().__init__(parent)
        self.analyzer = analyzer
        self.setMinimumHeight(70)
        self._levels = {}
        ui_clock().tick.connect(self._tick)

    def _tick(self, _n=0):
        if self.isVisible():
            self._levels = self.analyzer.levels()
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        n = len(self.BANDS)
        w = (self.width() - 8) / n
        h = self.height() - 16
        for i, (key, label) in enumerate(self.BANDS):
            x = 4 + i * w
            v = float(self._levels.get(key, 0.0))
            p.fillRect(QRectF(x + 3, 2, w - 6, h), QColor(theme.BG2))
            color = QColor(theme.WARN if key == "beat" else theme.ACCENT)
            p.fillRect(QRectF(x + 3, 2 + h * (1 - v), w - 6, h * v), color)
            p.setPen(QColor(theme.TEXT_DIM))
            p.drawText(QRectF(x, h + 2, w, 14), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class AudioPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.model = services.session.audio_settings
        self.analyzer = services.analyzer
        self.source = QComboBox()
        self.source.setToolTip("Analyse the internal playback mix or an input (microphone, line in, "
                               "virtual cable such as VB-Audio CABLE for system audio)")
        self.source.activated.connect(self._source_chosen)
        refresh = tool_button("restart", "Refresh device list")
        refresh.clicked.connect(self._fill_devices)
        self.status = QLabel()
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        self.gain = ValueSlider("Gain", 0.0, 8.0, 1.0, default=1.0, decimals=2, suffix="×")
        self.gain.valueChanged.connect(lambda v: self.model.set(gain=v))
        self.auto = QCheckBox("Auto gain (normalise to recent peaks)")
        self.auto.toggled.connect(lambda v: self.model.set(auto_gain=v))
        self.bass = ValueSlider("Bass up to", 60, 500, 250, default=250, decimals=0, suffix=" Hz")
        self.bass.valueChanged.connect(lambda v: self.model.set(bass_max=v))
        self.high = ValueSlider("Highs from", 1000, 12000, 4000, default=4000, decimals=0, suffix=" Hz")
        self.high.valueChanged.connect(lambda v: self.model.set(high_min=v))
        self.release = ValueSlider("Release", 0.02, 2.0, 0.25, default=0.25, decimals=2, suffix=" s")
        self.release.valueChanged.connect(lambda v: self.model.set(release=v))
        self.sens = ValueSlider("Beat sensitivity", 0, 1, 0.5, default=0.5, decimals=0, suffix=" %",
                                display_scale=100)
        self.sens.valueChanged.connect(lambda v: self.model.set(beat_sensitivity=v))
        self.meters = LevelMeters(self.analyzer)

        row = QHBoxLayout()
        row.addWidget(self.source, 1)
        row.addWidget(refresh)
        lay = QVBoxLayout()
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addWidget(section_label("Input"))
        lay.addLayout(row)
        lay.addWidget(self.status)
        lay.addWidget(self.meters)
        lay.addWidget(section_label("Analysis"))
        for w in (self.gain, self.auto, self.bass, self.high, self.release, self.sens):
            lay.addWidget(w)
        hint = QLabel("Use the bands as modulation sources: right-click any parameter → Modulate… → "
                      "Audio Bass / Mids / Highs / Volume / Beat.")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addStretch(1)
        inner = QWidget()
        inner.setLayout(lay)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(_scroll(inner))
        self.model.changed.connect(self._sync)
        self.analyzer.status_changed.connect(lambda t: self.status.setText(t))
        self._fill_devices()
        self._sync()

    def _fill_devices(self):
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem("Internal playback mix", ("internal", ""))
        for dev_id, name in self.analyzer.list_devices():
            self.source.addItem(f"Input: {name}", ("device", dev_id, name))
        self.source.blockSignals(False)
        self._sync()

    def _source_chosen(self, index):
        data = self.source.itemData(index)
        if data[0] == "internal":
            self.model.set(source="internal")
        else:
            self.model.set(source="device", device=data[1], device_name=data[2])

    def _sync(self):
        st = self.model.settings
        self.source.blockSignals(True)
        for i in range(self.source.count()):
            d = self.source.itemData(i)
            if (st.source == "internal" and d[0] == "internal") or \
                    (st.source == "device" and d[0] == "device" and st.device in (d[1], d[2])):
                self.source.setCurrentIndex(i)
                break
        self.source.blockSignals(False)
        self.gain.setValue(st.gain)
        self.auto.blockSignals(True)
        self.auto.setChecked(st.auto_gain)
        self.auto.blockSignals(False)
        self.bass.setValue(st.bass_max)
        self.high.setValue(st.high_min)
        self.release.setValue(st.release)
        self.sens.setValue(st.beat_sensitivity)
        self.status.setText(self.analyzer.status)


# ============================================================================ modulation
class ModulatorEditor(QWidget):
    """Edits one Modulator (all fields)."""

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.mod: Modulator | None = None
        self.enabled = QCheckBox("Enabled")
        self.source = QComboBox()
        self.source.setEditable(True)
        self.source.setToolTip("Source. MIDI/OSC controls appear once they were received; you can also type "
                               "midi:cc/1/7 or osc:/my/address")
        for group in (LFO_SOURCES, BEAT_SOURCES, AUDIO_SOURCES):
            for key, label in group.items():
                self.source.addItem(label, key)
        self.division = QComboBox()
        self.division.addItems(list(DIVISIONS))
        self.phase = ValueSlider("Phase", 0, 1, 0, default=0, decimals=2)
        self.mode = QComboBox()
        self.mode.addItems(["Add (around the set value)", "Range (min → max)"])
        self.amount = ValueSlider("Amount", -1, 1, 0.25, default=0.25, decimals=0, suffix=" %", display_scale=100)
        self.min = ValueSlider("Min", 0, 1, 0, default=0, decimals=0, suffix=" %", display_scale=100)
        self.max = ValueSlider("Max", 0, 1, 1, default=1, decimals=0, suffix=" %", display_scale=100)
        self.gain = ValueSlider("Strength", 0, 4, 1, default=1, decimals=2, suffix="×")
        self.smoothing = ValueSlider("Smoothing", 0, 0.99, 0, default=0, decimals=2)
        self.invert = QCheckBox("Invert")
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("", self.enabled)
        form.addRow("Source", self.source)
        form.addRow("Sync", self.division)
        form.addRow("", self.phase)
        form.addRow("Mode", self.mode)
        form.addRow("", self.amount)
        form.addRow("", self.min)
        form.addRow("", self.max)
        form.addRow("", self.gain)
        form.addRow("", self.smoothing)
        form.addRow("", self.invert)
        self.enabled.toggled.connect(lambda v: self._set(enabled=v))
        self.source.activated.connect(lambda i: self._set(source=self.source.itemData(i) or self.source.itemText(i)))
        self.source.lineEdit().editingFinished.connect(self._typed_source)
        self.division.currentTextChanged.connect(lambda t: self._set(division=t))
        self.phase.valueChanged.connect(lambda v: self._set(phase=v))
        self.mode.currentIndexChanged.connect(lambda i: self._set(mode=MODES[i]))
        self.amount.valueChanged.connect(lambda v: self._set(amount=v))
        self.min.valueChanged.connect(lambda v: self._set(min=v))
        self.max.valueChanged.connect(lambda v: self._set(max=v))
        self.gain.valueChanged.connect(lambda v: self._set(gain=v))
        self.smoothing.valueChanged.connect(lambda v: self._set(smoothing=v))
        self.invert.toggled.connect(lambda v: self._set(invert=v))
        self.set_modulator(None)

    def add_control_sources(self, keys):
        for key in keys:
            if self.source.findData(key) < 0:
                self.source.addItem(source_label(key), key)

    def _typed_source(self):
        text = self.source.currentText().strip()
        idx = self.source.findText(text)
        key = self.source.itemData(idx) if idx >= 0 else text
        if key and (key.startswith(("midi:", "osc:")) or idx >= 0):
            self._set(source=key)

    def _set(self, **kwargs):
        if self.mod is not None:
            self.session.modulation.update(self.mod.uid, **kwargs)
            self._visibility()

    def _visibility(self):
        m = self.mod
        if m is None:
            return
        synced = m.source in SYNCED
        self.division.setEnabled(synced)
        self.phase.setEnabled(m.source.startswith("lfo."))
        add = m.mode == "add"
        self.amount.setVisible(add)
        self.min.setVisible(not add)
        self.max.setVisible(not add)

    def set_modulator(self, mod: Modulator | None):
        self.mod = mod
        self.setEnabled(mod is not None)
        if mod is None:
            return
        widgets = (self.enabled, self.source, self.division, self.mode, self.invert)
        for w in widgets:
            w.blockSignals(True)
        self.enabled.setChecked(mod.enabled)
        if self.source.findData(mod.source) < 0:
            self.source.addItem(source_label(mod.source), mod.source)
        self.source.setCurrentIndex(self.source.findData(mod.source))
        self.division.setCurrentText(mod.division)
        self.mode.setCurrentIndex(MODES.index(mod.mode))
        self.invert.setChecked(mod.invert)
        for w in widgets:
            w.blockSignals(False)
        for w, v in ((self.phase, mod.phase), (self.amount, mod.amount), (self.min, mod.min), (self.max, mod.max),
                     (self.gain, mod.gain), (self.smoothing, mod.smoothing)):
            w.setValue(v)
        self._visibility()


class ModulationList(QWidget):
    """List of modulators (optionally only one target) + editor."""

    def __init__(self, services, target: str | None = None, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.target = target
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._selected)
        self.editor = ModulatorEditor(self.session)
        add = QPushButton(icon("plus"), " Add LFO" if target else " Add")
        add.setEnabled(target is not None)
        add.clicked.connect(self._add)
        rem = QPushButton(icon("trash"), " Remove")
        rem.clicked.connect(self._remove)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(rem)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        lay.addWidget(self.editor)
        self.session.modulation.changed.connect(self.refresh)
        services.control.message.connect(self._on_control)
        self._seen: set[str] = set()
        self.refresh()

    def _on_control(self, source, key, _value):
        k = f"{source}:{key}"
        if k not in self._seen:
            self._seen.add(k)
            self.editor.add_control_sources([k])

    def _mods(self):
        mods = list(self.session.modulation)
        return [m for m in mods if m.target == self.target] if self.target else mods

    def refresh(self):
        current = self.editor.mod.uid if self.editor.mod else None
        mods = self._mods()
        self.list.blockSignals(True)
        self.list.clear()
        row = -1
        for i, m in enumerate(mods):
            text = f"{source_label(m.source)}  →  {target_label(self.session, m.target)}"
            if m.source in SYNCED:
                text += f"  ({m.division})"
            item = QListWidgetItem(("" if m.enabled else "⏸ ") + text)
            item.setData(Qt.ItemDataRole.UserRole, m.uid)
            self.list.addItem(item)
            if m.uid == current:
                row = i
        self.list.blockSignals(False)
        if row < 0 and mods:
            row = 0
        self.list.setCurrentRow(row)
        self._selected(row)

    def _selected(self, row):
        mods = self._mods()
        mod = mods[row] if 0 <= row < len(mods) else None
        if mod is not self.editor.mod:
            self.editor.set_modulator(mod)

    def _add(self):
        if self.target:
            m = self.session.modulation.add(Modulator(self.target))
            self.editor.set_modulator(m)
            self.refresh()

    def _remove(self):
        if self.editor.mod is not None:
            self.session.modulation.remove(self.editor.mod.uid)
            self.editor.set_modulator(None)


class ModulationDialog(QDialog):
    def __init__(self, services, address: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Modulate — {target_label(services.session, address)}")
        self.resize(420, 560)
        body = ModulationList(services, address)
        if not services.session.modulation.for_target(address):
            body._add()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(body, 1)
        lay.addWidget(buttons)


class ModulationPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        hint = QLabel("All modulators of the project. Add one by right-clicking any parameter → Modulate…")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(hint)
        lay.addWidget(ModulationList(services), 1)


# ============================================================================ MIDI / OSC
class ControlPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.model = services.session.control
        self.manager = services.control
        # MIDI
        self.midi_on = QCheckBox("MIDI input")
        self.midi_on.toggled.connect(lambda v: self.model.set(midi_enabled=v))
        self.ports = QListWidget()
        self.ports.setMaximumHeight(90)
        self.ports.itemChanged.connect(self._ports_changed)
        refresh = tool_button("restart", "Rescan MIDI devices")
        refresh.clicked.connect(self._fill_ports)
        self.midi_status = QLabel()
        self.midi_status.setObjectName("dim")
        # OSC
        self.osc_on = QCheckBox("OSC input, UDP port")
        self.osc_on.toggled.connect(lambda v: self.model.set(osc_enabled=v))
        self.osc_port = QSpinBox()
        self.osc_port.setRange(1024, 65535)
        self.osc_port.setKeyboardTracking(False)
        self.osc_port.valueChanged.connect(lambda v: self.model.set(osc_in_port=v))
        self.out_on = QCheckBox("OSC output to")
        self.out_on.toggled.connect(lambda v: self.model.set(osc_out_enabled=v))
        self.out_host = QLineEdit()
        self.out_host.setFixedWidth(110)
        self.out_host.editingFinished.connect(lambda: self.model.set(osc_out_host=self.out_host.text().strip()))
        self.out_port = QSpinBox()
        self.out_port.setRange(1, 65535)
        self.out_port.setKeyboardTracking(False)
        self.out_port.valueChanged.connect(lambda v: self.model.set(osc_out_port=v))
        self.osc_status = QLabel()
        self.osc_status.setObjectName("dim")
        self.osc_status.setWordWrap(True)
        self.monitor = QLabel("Last message: —")
        self.monitor.setObjectName("dim")
        # learn globals
        self.learn_target = QComboBox()
        learn = QPushButton("Learn")
        learn.setToolTip("Map the next MIDI control / OSC message to the chosen target")
        learn.clicked.connect(self._learn_selected)
        # mappings
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Control", "Target", "Mode", "Min", "Max", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (2, 3, 4, 5):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)

        midi_row = QHBoxLayout()
        midi_row.addWidget(self.midi_on)
        midi_row.addStretch(1)
        midi_row.addWidget(refresh)
        osc_in = QHBoxLayout()
        osc_in.addWidget(self.osc_on)
        osc_in.addWidget(self.osc_port)
        osc_in.addStretch(1)
        osc_out = QHBoxLayout()
        osc_out.addWidget(self.out_on)
        osc_out.addWidget(self.out_host)
        osc_out.addWidget(QLabel(":"))
        osc_out.addWidget(self.out_port)
        osc_out.addStretch(1)
        learn_row = QHBoxLayout()
        learn_row.addWidget(self.learn_target, 1)
        learn_row.addWidget(learn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addWidget(section_label("MIDI"))
        lay.addLayout(midi_row)
        lay.addWidget(self.ports)
        lay.addWidget(self.midi_status)
        lay.addWidget(section_label("OSC"))
        lay.addLayout(osc_in)
        lay.addLayout(osc_out)
        lay.addWidget(self.osc_status)
        lay.addWidget(self.monitor)
        lay.addWidget(section_label("Mappings"))
        hint = QLabel("Right-click any slider → MIDI / OSC Learn, or learn a global target here. "
                      "Built-in OSC addresses: /lumina/layer/1/opacity, /lumina/column/1/launch, "
                      "/lumina/crossfader, /lumina/bpm, /lumina/tap … (see docs).")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        lay.addLayout(learn_row)
        lay.addWidget(self.table, 1)

        self.model.changed.connect(self._sync)
        self.model.mappings_changed.connect(self._fill_table)
        self.manager.status_changed.connect(self._sync)
        self.manager.message.connect(self._on_message)
        self.manager.learn_changed.connect(self._sync_learn)
        self.session.layers.columns_changed.connect(self._fill_targets)
        self.session.layers.order_changed.connect(self._fill_targets)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._status)
        self._status_timer.start()
        self._fill_ports()
        self._fill_targets()
        self._fill_table()
        self._sync()

    def _fill_ports(self):
        from lumina.control.midi import available_ports
        ports = available_ports()
        self.ports.blockSignals(True)
        self.ports.clear()
        sel = set(self.model.midi_inputs)
        for name in ports:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if (not sel or name in sel) else Qt.CheckState.Unchecked)
            self.ports.addItem(item)
        if not ports:
            item = QListWidgetItem("No MIDI devices found")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.ports.addItem(item)
        self.ports.blockSignals(False)
        self.manager.apply()

    def _ports_changed(self, _item):
        names = [self.ports.item(i).text() for i in range(self.ports.count())
                 if self.ports.item(i).checkState() == Qt.CheckState.Checked]
        all_names = [self.ports.item(i).text() for i in range(self.ports.count())]
        self.model.set(midi_inputs=[] if len(names) == len(all_names) else names)

    def _fill_targets(self):
        self.learn_target.clear()
        for t in global_targets(self.session):
            self.learn_target.addItem(t.label, t.address)

    def _learn_selected(self):
        addr = self.learn_target.currentData()
        if addr:
            self.manager.start_learn(addr)

    def _sync_learn(self, target):
        self.monitor.setText(f"Learning: {target_label(self.session, target)} — move a control / send OSC…"
                             if target else "Last message: —")

    def _on_message(self, source, key, value):
        if not self.manager.learn_target:
            self.monitor.setText(f"Last message: {describe_key(source, key)} = {value:.3f}")

    def _status(self):
        if not self.isVisible():
            return
        mgr = self.manager
        midi = mgr.midi
        if midi is not None:
            self.midi_status.setText(midi.error or ("Open: " + ", ".join(midi.opened) if midi.opened else
                                                    "No MIDI input open"))
        osc = mgr.osc
        if osc is not None:
            parts = []
            parts.append(f"listening on UDP {osc.listening_port}" if osc.listening_port else "input off")
            parts.append(f"{osc.received} received")
            if self.model.osc_out_enabled:
                parts.append(f"{osc.sent} sent")
            if osc.error:
                parts.append(osc.error)
            self.osc_status.setText(" · ".join(parts))

    def _sync(self):
        m = self.model
        for w, v in ((self.midi_on, m.midi_enabled), (self.osc_on, m.osc_enabled), (self.out_on, m.osc_out_enabled)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        for w, v in ((self.osc_port, m.osc_in_port), (self.out_port, m.osc_out_port)):
            w.blockSignals(True)
            w.setValue(int(v))
            w.blockSignals(False)
        if not self.out_host.hasFocus():
            self.out_host.setText(m.osc_out_host)
        self._status()

    def _fill_table(self):
        maps = list(self.model.mappings)
        self.table.setRowCount(len(maps))
        for r, m in enumerate(maps):
            self.table.setItem(r, 0, QTableWidgetItem(describe_key(m.source, m.key)))
            self.table.setItem(r, 1, QTableWidgetItem(target_label(self.session, m.target)))
            mode = QComboBox()
            mode.addItems(MAP_MODES)
            mode.setCurrentText(m.mode)
            mode.currentTextChanged.connect(lambda t, uid=m.uid: self.model.update_mapping(uid, mode=t))
            self.table.setCellWidget(r, 2, mode)
            for c, name in ((3, "min"), (4, "max")):
                spin = QDoubleSpinBox()
                spin.setRange(0.0, 1.0)
                spin.setSingleStep(0.05)
                spin.setValue(getattr(m, name))
                spin.setKeyboardTracking(False)
                spin.valueChanged.connect(lambda v, uid=m.uid, n=name: self.model.update_mapping(uid, **{n: v}))
                self.table.setCellWidget(r, c, spin)
            rm = tool_button("trash", "Remove mapping", size=20)
            rm.clicked.connect(lambda _=False, uid=m.uid: self.model.remove_mapping(uid))
            self.table.setCellWidget(r, 5, rm)


# ============================================================================ NDI
RESOLUTIONS = [("Source resolution", 0, 0), ("3840 × 2160", 3840, 2160), ("1920 × 1080", 1920, 1080),
               ("1280 × 720", 1280, 720), ("960 × 540", 960, 540), ("640 × 360", 640, 360)]
FPS_CHOICES = (24.0, 25.0, 30.0, 50.0, 60.0)


def _source_items(session) -> list[tuple[str, str]]:
    items = [("Final Output (mapped)", "output"), ("Composition", "composition")]
    for layer in reversed(session.layers.layers):
        items.append((f"Layer: {layer.name}", f"layer:{layer.uid}"))
    return items


class NdiPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.outputs = services.session.ndi
        from lumina.ndi.lib import DOWNLOAD_URL, NDILib
        status = QLabel(f"{NDILib.status()}" + ("" if NDILib.get() else f" — install the NDI Runtime ({DOWNLOAD_URL})"))
        status.setObjectName("dim")
        status.setWordWrap(True)
        add = QPushButton(icon("plus"), " Add NDI Output")
        add.clicked.connect(lambda: self.outputs.add())
        self.box = QVBoxLayout()
        self.box.setSpacing(8)
        self.sources = QListWidget()
        self.sources.setMaximumHeight(110)
        add_src = QPushButton("Add to Media Library")
        add_src.clicked.connect(self._add_source)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addWidget(status)
        lay.addWidget(section_label("NDI outputs (send)"))
        lay.addLayout(self.box)
        lay.addWidget(add)
        lay.addWidget(section_label("NDI sources on the network (receive)"))
        lay.addWidget(self.sources)
        lay.addWidget(add_src)
        lay.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(_scroll(inner))
        self.outputs.changed.connect(self._rebuild)
        self.session.layers.order_changed.connect(self._rebuild)
        from lumina.ndi.receiver import NDIFinder
        self.finder = NDIFinder.instance()
        self.finder.sources_changed.connect(self._fill_sources)
        if self.finder.start():
            self._fill_sources(self.finder.sources())
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._update_status)
        self._timer.start()
        self._status_labels: dict[str, QLabel] = {}
        self._rebuild()

    def _fill_sources(self, names):
        self.sources.clear()
        for n in names:
            self.sources.addItem(n)
        if not names:
            item = QListWidgetItem("searching…")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.sources.addItem(item)

    def _add_source(self):
        item = self.sources.currentItem()
        if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled:
            self.session.media.add_live("ndi", item.text(), item.text())

    def _rebuild(self):
        while self.box.count():
            w = self.box.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._status_labels = {}
        for cfg in self.outputs.outputs:
            self.box.addWidget(self._card(cfg))

    def _card(self, cfg) -> QWidget:
        box = QGroupBox()
        on = QCheckBox("Send")
        on.setChecked(cfg.enabled)
        on.toggled.connect(lambda v, uid=cfg.uid: self.outputs.update(uid, enabled=v))
        name = QLineEdit(cfg.name)
        name.setToolTip("NDI stream name (receivers see “COMPUTER (name)”)")
        name.editingFinished.connect(lambda uid=cfg.uid, w=name: self.outputs.update(uid, name=w.text().strip() or "Lumina"))
        src = QComboBox()
        for label, key in _source_items(self.session):
            src.addItem(label, key)
        src.setCurrentIndex(max(0, src.findData(cfg.source)))
        src.activated.connect(lambda i, uid=cfg.uid, w=src: self.outputs.update(uid, source=w.itemData(i)))
        res = QComboBox()
        for label, w, h in RESOLUTIONS:
            res.addItem(label, (w, h))
        res.setCurrentIndex(max(0, res.findData((cfg.width, cfg.height))))
        res.activated.connect(lambda i, uid=cfg.uid, w=res: self.outputs.update(uid, width=w.itemData(i)[0],
                                                                              height=w.itemData(i)[1]))
        fps = QComboBox()
        for f in FPS_CHOICES:
            fps.addItem(f"{f:g} fps", f)
        fps.setCurrentIndex(max(0, fps.findData(cfg.fps)))
        fps.activated.connect(lambda i, uid=cfg.uid, w=fps: self.outputs.update(uid, fps=w.itemData(i)))
        rm = tool_button("trash", "Remove this output", size=20)
        rm.clicked.connect(lambda _=False, uid=cfg.uid: self.outputs.remove(uid))
        status = QLabel()
        status.setObjectName("dim")
        self._status_labels[cfg.uid] = status
        top = QHBoxLayout()
        top.addWidget(on)
        top.addWidget(name, 1)
        top.addWidget(rm)
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow(top)
        form.addRow("Source", src)
        form.addRow("Size", res)
        form.addRow("Rate", fps)
        form.addRow(status)
        self._update_status()
        return box

    def _update_status(self):
        mgr = self.services.ndi
        for uid, label in self._status_labels.items():
            label.setText(mgr.stats(uid) if mgr is not None else "")


# ============================================================================ recording
class RecordPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.model = services.session.recording
        self.rec = services.recorder
        self.folder = QLineEdit()
        self.folder.editingFinished.connect(lambda: self.model.set(folder=self.folder.text().strip()))
        browse = QPushButton("…")
        browse.setFixedWidth(28)
        browse.clicked.connect(self._browse)
        open_dir = tool_button("folder", "Open the recordings folder")
        open_dir.clicked.connect(self._open_folder)
        self.name = QLineEdit()
        self.name.editingFinished.connect(lambda: self.model.set(name=self.name.text().strip() or "Lumina"))
        self.sources = QListWidget()
        self.sources.setMaximumHeight(110)
        self.sources.itemChanged.connect(self._sources_changed)
        self.format = QComboBox()
        self.format.addItems(list(FORMATS))
        self.format.currentTextChanged.connect(lambda t: self.model.set(format=t))
        self.quality = QComboBox()
        self.quality.addItems(QUALITIES)
        self.quality.currentTextChanged.connect(lambda t: self.model.set(quality=t))
        self.fps = QComboBox()
        for f in FPS_CHOICES:
            self.fps.addItem(f"{f:g} fps", f)
        self.fps.activated.connect(lambda i: self.model.set(fps=self.fps.itemData(i)))
        self.res = QComboBox()
        for label, w, h in RESOLUTIONS:
            self.res.addItem(label, (w, h))
        self.res.activated.connect(lambda i: self.model.set(width=self.res.itemData(i)[0],
                                                          height=self.res.itemData(i)[1]))
        self.encoder = QComboBox()
        self.encoder.addItem("Automatic (hardware if available)", "auto")
        for e in H264_ENCODERS:
            self.encoder.addItem(e, e)
        self.encoder.activated.connect(lambda i: self.model.set(encoder=self.encoder.itemData(i)))
        self.audio = QCheckBox("Record audio (internal playback mix)")
        self.audio.toggled.connect(lambda v: self.model.set(audio=v))

        self.btn_rec = QPushButton("● Record")
        self.btn_rec.setObjectName("primary")
        self.btn_rec.clicked.connect(self._record)
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.clicked.connect(self.rec.toggle_pause)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.clicked.connect(self.rec.stop)
        self.status = QLabel("idle")
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        self.last = QLabel("")
        self.last.setObjectName("dim")
        self.last.setWordWrap(True)
        self.last.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        folder_row.addWidget(open_dir)
        buttons = QHBoxLayout()
        buttons.addWidget(self.btn_rec)
        buttons.addWidget(self.btn_pause)
        buttons.addWidget(self.btn_stop)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Folder", folder_row)
        form.addRow("Name", self.name)
        form.addRow("Format", self.format)
        form.addRow("Quality", self.quality)
        form.addRow("Size", self.res)
        form.addRow("Rate", self.fps)
        form.addRow("H.264", self.encoder)
        form.addRow("", self.audio)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        lay.addLayout(buttons)
        lay.addWidget(self.status)
        lay.addWidget(section_label("Sources (one file each)"))
        lay.addWidget(self.sources)
        lay.addWidget(section_label("Settings"))
        lay.addLayout(form)
        lay.addWidget(self.last)
        lay.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(_scroll(inner))

        self.model.changed.connect(self._sync)
        self.session.layers.order_changed.connect(self._fill_sources)
        self.rec.state_changed.connect(self._state)
        self.rec.finished.connect(self._finished)
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._fill_sources()
        self._sync()
        self._state(self.rec.state)
        QTimer.singleShot(3000, self._mark_encoders)

    def _mark_encoders(self):
        for i in range(1, self.encoder.count()):
            name = self.encoder.itemData(i)
            if not encoder_works(name):
                self.encoder.setItemText(i, f"{name} (not available)")

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Recording folder", self.model.settings.folder)
        if path:
            self.model.set(folder=path)

    def _open_folder(self):
        folder = self.model.settings.folder
        os.makedirs(folder, exist_ok=True)
        subprocess.Popen(["explorer", os.path.normpath(folder)])

    def _fill_sources(self):
        sel = set(self.model.settings.sources)
        self.sources.blockSignals(True)
        self.sources.clear()
        for label, key in _source_items(self.session):
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if key in sel else Qt.CheckState.Unchecked)
            self.sources.addItem(item)
        self.sources.blockSignals(False)

    def _sources_changed(self, _item):
        keys = [self.sources.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.sources.count())
                if self.sources.item(i).checkState() == Qt.CheckState.Checked]
        self.model.set(sources=keys)

    def _record(self):
        if self.rec.state == "idle":
            self.rec.start()

    def _state(self, state):
        idle = state == "idle"
        self.btn_rec.setEnabled(idle)
        self.btn_pause.setEnabled(not idle)
        self.btn_stop.setEnabled(not idle)
        self.btn_pause.setText("Resume" if state == "paused" else "Pause")
        for w in (self.format, self.quality, self.fps, self.res, self.encoder, self.audio, self.sources,
                  self.folder, self.name):
            w.setEnabled(idle)
        self._tick()

    def _finished(self, paths):
        err = self.rec.last_error
        self.last.setText(("Error: " + err + "\n" if err else "Saved:\n") + "\n".join(paths))

    def _tick(self):
        if self.rec.state == "idle":
            self.status.setText("idle" if not self.rec.last_error else f"Error: {self.rec.last_error}")
        else:
            prefix = {"recording": "● REC", "paused": "❚❚ paused"}.get(self.rec.state, "starting")
            self.status.setText(f"{prefix} · {self.rec.stats()}")

    def _sync(self):
        st = self.model.settings
        if not self.folder.hasFocus():
            self.folder.setText(st.folder)
        if not self.name.hasFocus():
            self.name.setText(st.name)
        for combo, value in ((self.format, st.format), (self.quality, st.quality)):
            combo.blockSignals(True)
            combo.setCurrentText(value)
            combo.blockSignals(False)
        self.fps.setCurrentIndex(max(0, self.fps.findData(st.fps)))
        self.res.setCurrentIndex(max(0, self.res.findData((st.width, st.height))))
        self.encoder.setCurrentIndex(max(0, self.encoder.findData(st.encoder)))
        self.audio.blockSignals(True)
        self.audio.setChecked(st.audio)
        self.audio.blockSignals(False)
        self._fill_sources()
