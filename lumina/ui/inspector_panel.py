"""Clip inspector: source, transform, playback and the effect chain of the selected clip (+ presets),
plus the composition (master) effect chain that runs on the finished mix.

The inspector edits the clip selected in the clip grid (or the active clip of
the selected layer). Effect parameter controls are generated from the effect's
ParamSpecs, so new effects (built-in or plugins) get a UI automatically. Every
slider carries its parameter address, so right-clicking offers modulation and
MIDI/OSC learn.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
                               QScrollArea, QToolButton, QVBoxLayout, QWidget)

from lumina.clips.clip import LAYER_BLEND, Clip
from lumina.clips.transform import TRANSFORM_PARAMS
from lumina.core.enums import BLEND_MODES, FIT_LABELS, FIT_MODES, GLOBAL_TRANSITION, TRANSITIONS
from lumina.core.params import BOOL, CHOICE, COLOR, FILE, FLOAT, INT, ParamSpec
from lumina.effects.base import EffectInstance, effects_by_category
from lumina.effects.presets import PRESET_EXT
from lumina.ui import theme
from lumina.ui.icons import icon
from lumina.ui.widgets import CollapsibleSection, ColorButton, NumericSlider, ValueSlider, tool_button

STROBE_WARN_HZ = 3.0


class FolderPlayerPanel(QWidget):
    """Settings + transport of a folder player (lumina/inputs/folder.py). Edits MediaItem.options only."""

    def __init__(self, session, parent=None):
        super().__init__(parent)
        from lumina.inputs.folder import DEFAULTS, MAX_CROSSFADE
        self.session = session
        self.item = None
        self.status = QLabel("")
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        self.crossfade = ValueSlider("Crossfade", 0, MAX_CROSSFADE, DEFAULTS["crossfade"],
                                     default=DEFAULTS["crossfade"], decimals=2, suffix=" s")
        self.crossfade.setToolTip("Cross-fade between two clips (0 = hard cut)")
        self.crossfade.valueChanged.connect(lambda v: self._set(crossfade=v))
        self.random_start = QCheckBox("Random start point")
        self.random_start.setToolTip("Long clips start at a random position instead of the beginning")
        self.random_start.toggled.connect(lambda v: self._set(random_start=v))
        self.max_enabled = QCheckBox("Max duration")
        self.max_enabled.setToolTip("Play every clip for a random time between min and max, then switch")
        self.max_enabled.toggled.connect(lambda v: self._set(max_enabled=v))
        self.max_min, self.max_max = QDoubleSpinBox(), QDoubleSpinBox()
        for w, key in ((self.max_min, "max_min"), (self.max_max, "max_max")):
            w.setRange(1, 3600)
            w.setDecimals(0)
            w.setSuffix(" s")
            w.setValue(DEFAULTS[key])
            w.editingFinished.connect(self._set_range)
        self.max_min.setToolTip("Minimum play time per clip")
        self.max_max.setToolTip("Maximum play time per clip")
        self.skip = QPushButton(icon("next"), " Skip")
        self.skip.setToolTip("Fade to the next random clip now")
        self.skip.clicked.connect(lambda: self.item and self.session.media.request_action(self.item.uid, "skip"))
        self.pause = QPushButton(icon("pause"), " Pause")
        self.pause.setCheckable(True)
        self.pause.setToolTip("Pause / resume the folder player (all clips that use it)")
        self.pause.toggled.connect(lambda v: self._set(paused=v))
        rng = QHBoxLayout()
        rng.setContentsMargins(0, 0, 0, 0)
        rng.addWidget(self.max_enabled)
        rng.addWidget(self.max_min, 1)
        rng.addWidget(QLabel("–"))
        rng.addWidget(self.max_max, 1)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addWidget(self.skip, 1)
        buttons.addWidget(self.pause, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(self.status)
        lay.addWidget(self.crossfade)
        lay.addWidget(self.random_start)
        lay.addLayout(rng)
        lay.addLayout(buttons)
        hint = QLabel("Sound is always muted. Broken files are skipped (see the log).")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        from lumina.inputs.folder import EVENTS
        EVENTS.changed.connect(lambda _key: self.refresh_status())
        session.media.options_changed.connect(lambda uid: self.item and uid == self.item.uid and self.sync())

    def set_item(self, item) -> None:
        self.item = item
        self.crossfade.address = f"media:{item.uid}:crossfade" if item else None
        self.sync()

    def _set(self, **options) -> None:
        if self.item is not None:
            self.session.media.set_options(self.item.uid, **options)

    def _set_range(self) -> None:
        lo, hi = self.max_min.value(), self.max_max.value()
        if hi < lo:
            hi = lo
            self.max_max.setValue(hi)
        self._set(max_min=lo, max_max=hi)

    def sync(self) -> None:
        from lumina.inputs.folder import normalize_options
        if self.item is None:
            return
        o = normalize_options(self.item.options)
        self.crossfade.setValue(o["crossfade"])
        for w, v in ((self.random_start, o["random_start"]), (self.max_enabled, o["max_enabled"]),
                     (self.pause, o["paused"])):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        for w, key in ((self.max_min, "max_min"), (self.max_max, "max_max")):
            if not w.hasFocus():
                w.blockSignals(True)
                w.setValue(o[key])
                w.blockSignals(False)
        self.max_min.setEnabled(o["max_enabled"])
        self.max_max.setEnabled(o["max_enabled"])
        self.refresh_status()

    def capture(self):
        if self.item is None:
            return None
        from lumina.inputs.live import HUB
        return HUB.capture(f"{self.item.kind}:{self.item.device}")

    def refresh_status(self) -> None:
        if self.item is None:
            return
        cap = self.capture()
        text = cap.status_text() if cap is not None else "not in use (starts when a clip plays it)"
        self.status.setText(f"{self.item.device}\n{text}")


def param_widget(spec: ParamSpec, value, on_change, address: str | None = None) -> QWidget:
    if spec.kind in (FLOAT, INT):
        decimals = 0 if spec.kind == INT else (0 if spec.step >= 1 else (1 if spec.step >= 0.1 else 2))
        w = ValueSlider(spec.label, spec.min, spec.max, value, default=spec.default, decimals=decimals,
                        suffix=f" {spec.suffix}" if spec.suffix and spec.suffix not in ("°",) else spec.suffix,
                        integer=spec.kind == INT)
        w.valueChanged.connect(on_change)
        w.set_value = w.setValue
        w.address = address if spec.modulatable else None
        return w
    if spec.kind == BOOL:
        w = QCheckBox(spec.label)
        w.setChecked(bool(value))
        w.toggled.connect(on_change)
        w.set_value = w.setChecked
        return w
    if spec.kind == CHOICE:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel(spec.label)
        lbl.setObjectName("dim")
        combo = QComboBox()
        combo.addItems(spec.choices)
        combo.setCurrentIndex(int(value))
        combo.currentIndexChanged.connect(on_change)
        lay.addWidget(lbl)
        lay.addWidget(combo, 1)
        box.set_value = combo.setCurrentIndex
        box.blockSignals = combo.blockSignals
        return box
    if spec.kind == COLOR:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel(spec.label)
        lbl.setObjectName("dim")
        btn = ColorButton(value)
        btn.colorChanged.connect(on_change)
        lay.addWidget(lbl)
        lay.addWidget(btn, 1)
        box.set_value = btn.set_rgb
        return box
    if spec.kind == FILE:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        edit = QLineEdit(str(value))
        edit.setPlaceholderText(spec.label)
        edit.setReadOnly(True)
        btn = QPushButton("…")
        btn.setFixedWidth(28)
        clear = tool_button("close", "Clear", size=20)

        def browse():
            path, _ = QFileDialog.getOpenFileName(box, spec.label, edit.text(), spec.file_filter)
            if path:
                on_change(path)

        btn.clicked.connect(browse)
        clear.clicked.connect(lambda: on_change(""))
        lay.addWidget(edit, 1)
        lay.addWidget(btn)
        lay.addWidget(clear)
        box.set_value = lambda v: edit.setText(str(v))
        return box
    raise ValueError(spec.kind)


class EffectCard(QFrame):
    """One effect of a chain. `target` is the Clip (anything with the effect-chain API)."""

    bpm_getter = None   # set by the inspector: returns the current BPM (strobe warning)
    live_getter = None  # set by the inspector: live_getter(target) -> True if its source is a live input

    def __init__(self, target, inst: EffectInstance, parent=None):
        super().__init__(parent)
        self.target = target
        self.inst = inst
        self.setObjectName("card")
        self._widgets: dict[str, QWidget] = {}

        head = QHBoxLayout()
        head.setSpacing(4)
        self.enabled = QCheckBox()
        self.enabled.setChecked(inst.enabled)
        self.enabled.setToolTip("Enable / bypass effect")
        self.enabled.toggled.connect(lambda v: target.set_effect_enabled(inst.uid, v))
        self.collapse = QToolButton()
        self.collapse.setText(inst.name)
        self.collapse.setCheckable(True)
        self.collapse.setChecked(True)
        self.collapse.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.collapse.setStyleSheet("QToolButton { border: none; background: transparent; font-weight: 600; "
                                    "text-align: left; padding: 2px; } QToolButton:checked { color: %s; "
                                    "background: transparent; }" % theme.TEXT)
        self.collapse.toggled.connect(self._toggle_body)
        head.addWidget(self.enabled)
        head.addWidget(self.collapse, 1)
        for name, tip, cb in (("up", "Move up", lambda: target.move_effect(inst.uid, -1)),
                              ("down", "Move down", lambda: target.move_effect(inst.uid, +1)),
                              ("reset", "Reset parameters", self._reset),
                              ("close", "Remove effect", lambda: target.remove_effect(inst.uid))):
            b = tool_button(name, tip, size=20)
            b.clicked.connect(cb)
            head.addWidget(b)

        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 2, 0, 0)
        body.setSpacing(4)
        definition = inst.definition
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color: {theme.WARN};")
        self.warning.hide()
        if definition is None:
            msg = QLabel("Effect not available (missing plugin). It is kept but bypassed.")
            msg.setWordWrap(True)
            msg.setStyleSheet(f"color: {theme.WARN};")
            body.addWidget(msg)
        else:
            if definition.description:
                self.collapse.setToolTip(definition.description)
            for spec in definition.params:
                w = param_widget(spec, inst.values.get(spec.name, spec.default),
                                 lambda v, n=spec.name: self._changed(n, v), f"fx:{inst.uid}:{spec.name}")
                self._widgets[spec.name] = w
                body.addWidget(w)
            self.matte_status = None
            if definition.matte:
                from lumina.ai.matting import MATTING
                self.matte_status = QLabel()
                self.matte_status.setWordWrap(True)
                self.matte_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                body.addWidget(self.matte_status)
                MATTING.events.changed.connect(self._update_matte_status)
                self._update_matte_status()
            body.addWidget(self.warning)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 6)
        lay.setSpacing(2)
        lay.addLayout(head)
        lay.addWidget(self.body)
        self._check_warning()

    def _changed(self, name, value):
        self.target.set_effect_value(self.inst.uid, name, value)
        self._check_warning()

    def _update_matte_status(self):
        from lumina.ai.matting import ERROR, MATTING, NO_MODEL
        live = EffectCard.live_getter is None or EffectCard.live_getter(self.target)
        text = f"Model: {MATTING.status_text()}" if live else \
            "No effect here: works in the effect chain of clips with a live input (camera, GoPro, NDI, folder player)."
        bad = not live or MATTING.state in (ERROR, NO_MODEL)
        if text != self.matte_status.text():
            self.matte_status.setText(text)
            self.matte_status.setStyleSheet(f"color: {theme.WARN};" if bad else "")

    def _check_warning(self):
        """Photosensitivity warning for fast strobing."""
        if self.inst.effect_id != "strobe":
            return
        from lumina.effects.builtin import strobe_rate_hz
        hz = strobe_rate_hz(self.inst.values, EffectCard.bpm_getter() if EffectCard.bpm_getter else 120.0)
        if hz > STROBE_WARN_HZ:
            self.warning.setText(f"⚠ Fast flashing ({hz:.1f} Hz) can trigger seizures in people with photosensitive "
                                 "epilepsy. The output is limited by the strobe safety limit (Settings).")
            self.warning.show()
        else:
            self.warning.hide()

    def _toggle_body(self, expanded: bool):
        self.body.setVisible(expanded)

    def _reset(self):
        d = self.inst.definition
        if d is None:
            return
        for spec in d.params:
            self.target.set_effect_value(self.inst.uid, spec.name, spec.default)
        self.sync()

    def sync(self, name: str | None = None):
        if name == "enabled" or name is None:
            self.enabled.blockSignals(True)
            self.enabled.setChecked(self.inst.enabled)
            self.enabled.blockSignals(False)
        for pname, w in self._widgets.items():
            if name in (None, pname):
                w.blockSignals(True)
                w.set_value(self.inst.values[pname])
                w.blockSignals(False)
        self._check_warning()


class EffectChainEditor(QWidget):
    """Add-effect button, preset row and effect cards for one effect chain (a Clip or the
    composition EffectChain). `set_target(None)` disables it."""

    def __init__(self, session, noun: str = "clip", parent=None):
        super().__init__(parent)
        self.session = session
        self.noun = noun
        self.target = None
        self._cards: dict[str, EffectCard] = {}

        self.add_fx = QPushButton(icon("fx"), " Add Effect")
        self.add_fx.setObjectName("primary")
        self.add_fx.clicked.connect(self._show_add_menu)
        self.presets = QComboBox()
        self.presets.setToolTip("Effect presets")
        self.presets.setMinimumWidth(70)
        apply_btn = tool_button("import", f"Apply preset to {noun} (replaces effects)")
        apply_btn.clicked.connect(self._apply_preset)
        save_btn = tool_button("save", f"Save {noun} effects as preset")
        save_btn.clicked.connect(self._save_preset)
        more = tool_button("menu", "Preset file actions")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        pm = QMenu(more)
        pm.addAction(f"Append preset to {noun}", lambda: self._apply_preset(append=True))
        pm.addAction("Export preset…", self._export_preset)
        pm.addAction("Import preset…", self._import_preset)
        pm.addSeparator()
        pm.addAction("Delete preset", self._delete_preset)
        more.setMenu(pm)
        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        preset_row.addWidget(QLabel("Preset"))
        preset_row.addWidget(self.presets, 1)
        for b in (apply_btn, save_btn, more):
            preset_row.addWidget(b)

        self.cards_box = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_box)
        self.cards_layout.setContentsMargins(0, 0, 0, 0)
        self.cards_layout.setSpacing(6)
        self.empty_hint = QLabel("No effects. Use “Add Effect” to build a chain;\n"
                                 "effects are processed top to bottom.")
        self.empty_hint.setObjectName("dim")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.add_fx)
        lay.addLayout(preset_row)
        lay.addWidget(self.cards_box)
        lay.addWidget(self.empty_hint)

        session.presets.changed.connect(self._refresh_presets)
        self._refresh_presets()
        self.set_target(None)

    def set_target(self, target) -> None:
        if self.target is not None:
            for sig, slot in ((self.target.effects_changed, self.rebuild),
                              (self.target.effect_value_changed, self._on_value_changed)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self.target = target
        if target is not None:
            target.effects_changed.connect(self.rebuild)
            target.effect_value_changed.connect(self._on_value_changed)
        self.add_fx.setEnabled(target is not None)
        self.presets.setEnabled(target is not None)
        self.rebuild()

    @property
    def cards(self) -> dict[str, EffectCard]:
        return self._cards

    def rebuild(self):
        for card in self._cards.values():
            card.deleteLater()
        self._cards.clear()
        effects = self.target.effects if self.target is not None else []
        for inst in effects:
            card = EffectCard(self.target, inst)
            self._cards[inst.uid] = card
            self.cards_layout.addWidget(card)
        self.empty_hint.setVisible(not effects)

    def _on_value_changed(self, uid: str, name: str):
        card = self._cards.get(uid)
        if card is not None:
            card.sync(name)

    def _show_add_menu(self):
        if self.target is None:
            return
        menu = QMenu(self)
        for category, defs in sorted(effects_by_category().items()):
            sub = menu.addMenu(category)
            for d in sorted(defs, key=lambda d: d.name):
                act = sub.addAction(d.name, lambda eid=d.id: self.target.add_effect(eid))
                if d.description:
                    act.setToolTip(d.description)
            sub.setToolTipsVisible(True)
        menu.exec(self.add_fx.mapToGlobal(self.add_fx.rect().bottomLeft()))

    # --- presets ---------------------------------------------------------
    def _refresh_presets(self):
        current = self.presets.currentText()
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItems(self.session.presets.names())
        if current:
            self.presets.setCurrentText(current)
        self.presets.blockSignals(False)

    def _apply_preset(self, append: bool = False):
        name = self.presets.currentText()
        if not name or self.target is None:
            return
        insts = self.session.presets.instances(name)
        self.target.set_effects((self.target.effects if append else []) + insts)

    def _save_preset(self):
        if self.target is None or not self.target.effects:
            QMessageBox.information(self, "Save preset", f"The {self.noun} has no effects to save.")
            return
        name, ok = QInputDialog.getText(self, "Save effect preset", "Preset name:",
                                        text=self.presets.currentText() or
                                        f"{self.target.display_name(self.session.media)} FX")
        if ok and name.strip():
            self.session.presets.save(name.strip(), self.target.effects)
            self.presets.setCurrentText(name.strip())

    def _export_preset(self):
        name = self.presets.currentText()
        if not name:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export preset", f"{name}{PRESET_EXT}",
                                              f"Lumina effect preset (*{PRESET_EXT})")
        if path:
            self.session.presets.export(name, path)

    def _import_preset(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import preset", "", f"Lumina effect preset (*{PRESET_EXT})")
        if path:
            try:
                name = self.session.presets.import_file(path)
                self.presets.setCurrentText(name)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Import preset", str(exc))

    def _delete_preset(self):
        name = self.presets.currentText()
        if name and QMessageBox.question(self, "Delete preset", f"Delete preset “{name}”?") \
                == QMessageBox.StandardButton.Yes:
            self.session.presets.delete(name)


class InspectorPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.clip: Clip | None = None
        self.layer = None
        self._mix_watched = None
        EffectCard.bpm_getter = lambda: self.session.clock.bpm

        def is_live(target) -> bool:
            item = self.session.media.get(getattr(target, "media_id", None))
            return item is not None and item.is_live

        EffectCard.live_getter = is_live

        # --- clip section
        self.title = QLabel("No clip selected")
        self.title.setObjectName("title")
        self.subtitle = QLabel("")
        self.subtitle.setObjectName("dim")
        self.subtitle.setWordWrap(True)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("(media name)")
        self.name_edit.editingFinished.connect(lambda: self.clip and self.clip.set("name", self.name_edit.text()))
        self.source = QComboBox()
        self.source.setToolTip("Input of this clip (video, image, camera, NDI)")
        self.source.activated.connect(lambda i: self.clip and self.clip.set("media_id", self.source.itemData(i)))
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Name", self.name_edit)
        form.addRow("Source", self.source)

        # --- transform
        self.tf: dict[str, NumericSlider] = {}
        tf_box = QWidget()
        tfl = QVBoxLayout(tf_box)
        tfl.setContentsMargins(0, 0, 0, 0)
        tfl.setSpacing(3)
        for spec in TRANSFORM_PARAMS:
            pct = spec.name in ("scale", "scale_x", "scale_y")
            w = NumericSlider(spec.label, spec.min, spec.max, spec.default, spec.default,
                              decimals=1 if pct or spec.name == "rotation" else 0,
                              suffix=" %" if pct else ("°" if spec.name == "rotation" else " px"),
                              display_scale=100 if pct else 1)
            if spec.name.startswith("scale"):
                w.slider.maximum = 4.0  # comfortable slider range; spin box allows up to 800 %
            w.valueChanged.connect(lambda v, n=spec.name: self.clip and self.clip.set_transform(n, v))
            self.tf[spec.name] = w
            tfl.addWidget(w)
        reset_tf = QPushButton(icon("reset"), " Reset Transform")
        reset_tf.clicked.connect(lambda: self.clip and self.clip.reset_transform())
        tfl.addWidget(reset_tf)

        # --- playback / mixing of the clip
        self.fit = QComboBox()
        for m in FIT_MODES:
            self.fit.addItem(FIT_LABELS[m], m)
        self.fit.currentIndexChanged.connect(lambda i: self.clip and self.clip.set("fit_mode", self.fit.itemData(i)))
        self.clip_opacity = ValueSlider("Clip Opacity", 0, 1, 1, default=1, decimals=0, suffix=" %", display_scale=100)
        self.clip_opacity.valueChanged.connect(lambda v: self.clip and self.clip.set("opacity", v))
        self.blend = QComboBox()
        self.blend.addItem("Layer blend mode", LAYER_BLEND)
        for b in BLEND_MODES:
            self.blend.addItem(b, b)
        self.blend.currentIndexChanged.connect(lambda i: self.clip and self.clip.set("blend_mode", self.blend.itemData(i)))
        self.loop = QCheckBox("Loop")
        self.loop.toggled.connect(lambda v: self.clip and self.clip.set("loop", v))
        self.retrigger = QCheckBox("Restart on launch")
        self.retrigger.setToolTip("Launching the clip starts it from the beginning")
        self.retrigger.toggled.connect(lambda v: self.clip and self.clip.set("retrigger", v))
        self.speed = ValueSlider("Speed", 0.05, 4.0, 1.0, default=1.0, decimals=2, suffix="×")
        self.speed.setToolTip("Playback speed (audio is muted when ≠ 1×)")
        self.speed.valueChanged.connect(lambda v: self.clip and self.clip.set("speed", v))
        checks = QHBoxLayout()
        checks.addWidget(self.loop)
        checks.addWidget(self.retrigger)
        pb = QFormLayout()
        pb.setContentsMargins(0, 0, 0, 0)
        pb.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        pb.addRow("Fit", self.fit)
        pb.addRow("", self.clip_opacity)
        pb.addRow("Blend", self.blend)
        pb.addRow("", self.speed)
        pb.addRow("", checks)

        # --- layer transition
        self.layer_transition = QComboBox()
        self.layer_transition.addItem("Global (deck default)", GLOBAL_TRANSITION)
        for t in TRANSITIONS:
            self.layer_transition.addItem(t, t)
        self.layer_transition.currentIndexChanged.connect(
            lambda i: self.layer and self.layer.set("transition", self.layer_transition.itemData(i)))
        self.layer_duration = ValueSlider("Duration", 0, 5, 0.5, default=0.5, decimals=2, suffix=" s")
        self.layer_duration.valueChanged.connect(lambda v: self.layer and self.layer.set("transition_duration", v))
        lt = QFormLayout()
        lt.setContentsMargins(0, 0, 0, 0)
        lt.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        lt.addRow("Transition", self.layer_transition)
        lt.addRow("", self.layer_duration)

        # --- effect chains
        self.fx_editor = EffectChainEditor(self.session, "clip")
        self.mix_editor = EffectChainEditor(self.session, "clip mix")
        mix_hint = QLabel("Run on the whole composition while this clip plays (e.g. the color grade of a "
                          "look that combines several layers). They switch off with the clip.")
        mix_hint.setObjectName("dim")
        mix_hint.setWordWrap(True)
        self.master_editor = EffectChainEditor(self.session, "composition")
        self.master_editor.set_target(self.session.master_fx)
        master_hint = QLabel("Run on the finished mix of all layers (before mapping / output).")
        master_hint.setObjectName("dim")
        master_hint.setWordWrap(True)

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(8, 8, 8, 8)
        cl.setSpacing(8)
        self.clip_head = QWidget()
        ch = QVBoxLayout(self.clip_head)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.addWidget(self.title)
        ch.addWidget(self.subtitle)
        ch.addLayout(form)
        self.sec_effects = CollapsibleSection("Effects", "inspector.effects")
        self.sec_effects.add_widget(self.fx_editor)
        self.sec_mix = CollapsibleSection("Mix effects (while playing)", "inspector.mix", expanded=False)
        self.sec_mix.add_widget(mix_hint)
        self.sec_mix.add_widget(self.mix_editor)
        self.sec_transform = CollapsibleSection("Transform", "inspector.transform")
        self.sec_transform.add_widget(tf_box)
        self.sec_playback = CollapsibleSection("Clip playback & mix", "inspector.playback")
        self.sec_playback.add_layout(pb)
        self.sec_transition = CollapsibleSection("Layer transition", "inspector.transition")
        self.sec_transition.add_layout(lt)
        self.folder_panel = FolderPlayerPanel(self.session)
        self.sec_folder = CollapsibleSection("Folder player", "inspector.folder")
        self.sec_folder.add_widget(self.folder_panel)
        self.sec_folder.setVisible(False)
        self.sec_master = CollapsibleSection("Composition effects", "inspector.master", expanded=False)
        self.sec_master.add_widget(master_hint)
        self.sec_master.add_widget(self.master_editor)
        for w in (self.clip_head, self.sec_folder, self.sec_effects, self.sec_mix, self.sec_transform, self.sec_playback,
                  self.sec_transition, self.sec_master):
            cl.addWidget(w)
        cl.addStretch(1)
        self.content = content
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

        deck = self.session.layers
        deck.selection_changed.connect(self.refresh_binding)
        deck.grid_changed.connect(self.refresh_binding)
        self.session.master_fx.effects_changed.connect(self._update_master_title)
        self.session.composition_changed.connect(self._update_position_scale)
        self.session.media.item_added.connect(lambda _: self._fill_sources())
        self.session.media.item_removed.connect(lambda _: self._fill_sources())
        self._fill_sources()
        self._update_master_title()
        self.refresh_binding()

    # --- binding ----------------------------------------------------------------
    def refresh_binding(self):
        deck = self.session.layers
        clip, layer = deck.selected_clip, deck.current
        if clip is self.clip and layer is self.layer:
            return
        self.set_clip(clip, layer)

    def set_clip(self, clip: Clip | None, layer=None):
        if self.clip is not None:
            try:
                self.clip.changed.disconnect(self._on_clip_changed)
            except (RuntimeError, TypeError):
                pass
        if self.layer is not None:
            try:
                self.layer.changed.disconnect(self._on_layer_changed)
            except (RuntimeError, TypeError):
                pass
        self.clip, self.layer = clip, layer
        if clip is not None:
            clip.changed.connect(self._on_clip_changed)
        if layer is not None:
            layer.changed.connect(self._on_layer_changed)
        for w in (self.clip_head, self.sec_effects, self.sec_transform, self.sec_playback):
            w.setEnabled(clip is not None or layer is not None)
        self.sec_transition.setEnabled(layer is not None)
        for w in (self.name_edit, self.source):
            w.setEnabled(clip is not None)
        for name, w in self.tf.items():
            w.address = f"clip:{clip.uid}:transform.{name}" if clip else None
        self.clip_opacity.address = f"clip:{clip.uid}:opacity" if clip else None
        self.speed.address = f"clip:{clip.uid}:speed" if clip else None
        self._update_position_scale()
        self._on_clip_changed()
        self._on_layer_changed()
        self.fx_editor.set_target(clip)
        if self._mix_watched is not None:
            try:
                self._mix_watched.effects_changed.disconnect(self._update_mix_title)
            except (RuntimeError, TypeError):
                pass
        self._mix_watched = clip.mix_fx if clip is not None else None
        if self._mix_watched is not None:
            self._mix_watched.effects_changed.connect(self._update_mix_title)
        self.mix_editor.set_target(self._mix_watched)
        self.sec_mix.setEnabled(clip is not None)
        self._update_mix_title()

    def _update_position_scale(self):
        w, h = self.session.composition_size
        self.tf["pos_x"].set_display_scale(w)
        self.tf["pos_y"].set_display_scale(h)
        size = self.services.engine.clip_source_size(self.clip.uid) if self.clip else None
        cw, ch = size or (w, h)
        self.tf["anchor_x"].set_display_scale(cw)
        self.tf["anchor_y"].set_display_scale(ch)

    def _fill_sources(self):
        self.source.blockSignals(True)
        self.source.clear()
        for item in self.session.media:
            prefix = {"camera": "CAM · ", "ndi": "NDI · ", "gopro": "GoPro · ", "folder": "DIR · ",
                      "image": "IMG · "}.get(item.kind, "VID · ")
            self.source.addItem(prefix + item.name, item.uid)
        self.source.blockSignals(False)
        self._sync_source()

    def _sync_source(self):
        self.source.blockSignals(True)
        idx = self.source.findData(self.clip.media_id) if self.clip else -1
        self.source.setCurrentIndex(idx)
        self.source.blockSignals(False)

    def _on_clip_changed(self, prop: str | None = None):
        c = self.clip
        deck = self.session.layers
        if c is None:
            self._sync_folder(None)
            self.title.setText("No clip selected")
            self.subtitle.setText("Select a clip in the clip grid (Ctrl+click selects without launching).")
            return
        self.title.setText(c.display_name(self.session.media))
        layer = self.layer
        col = layer.column_of(c.uid) if layer else None
        item = self.session.media.get(c.media_id)
        state = "playing" if layer and layer.active_clip is c else "not launched (preview)"
        where = f"{layer.name} · {deck.columns[col]}" if layer and col is not None and col < len(deck.columns) else ""
        self.subtitle.setText(f"{where} · {state}\n{item.describe() if item else 'no source'}")
        if prop in (None, "name"):
            self.name_edit.setText(c.name)
        if prop in (None, "media_id"):
            self._sync_source()
            self._update_position_scale()
            self._sync_folder(item)
        if prop in (None, "transform"):
            for name, w in self.tf.items():
                w.setValue(getattr(c.transform, name))
        if prop in (None, "fit_mode", "opacity", "blend_mode", "loop", "retrigger", "speed"):
            self.fit.blockSignals(True)
            self.fit.setCurrentIndex(FIT_MODES.index(c.fit_mode))
            self.fit.blockSignals(False)
            self.clip_opacity.setValue(c.opacity)
            self.speed.setValue(c.speed)
            self.blend.blockSignals(True)
            self.blend.setCurrentIndex(max(0, self.blend.findData(c.blend_mode)))
            self.blend.blockSignals(False)
            for w, v in ((self.loop, c.loop), (self.retrigger, c.retrigger)):
                w.blockSignals(True)
                w.setChecked(v)
                w.blockSignals(False)

    def _sync_folder(self, item) -> None:
        folder = item if item is not None and item.kind == "folder" else None
        self.sec_folder.setVisible(folder is not None)
        if folder is not self.folder_panel.item:
            self.folder_panel.set_item(folder)

    def _on_layer_changed(self, prop: str | None = None):
        l = self.layer
        if l is None:
            return
        self.layer_transition.blockSignals(True)
        self.layer_transition.setCurrentIndex(max(0, self.layer_transition.findData(l.transition)))
        self.layer_transition.blockSignals(False)
        self.layer_duration.setValue(l.transition_duration)
        if prop == "media_id":
            self._on_clip_changed()

    def _update_mix_title(self):
        chain = self._mix_watched
        n = sum(1 for e in chain.effects if e.enabled) if chain is not None else 0
        self.sec_mix.header.setText(f"MIX EFFECTS (WHILE PLAYING) ({n})" if n else "MIX EFFECTS (WHILE PLAYING)")

    def _update_master_title(self):
        n = sum(1 for e in self.session.master_fx.effects if e.enabled)
        self.sec_master.header.setText(f"COMPOSITION EFFECTS ({n})" if n else "COMPOSITION EFFECTS")

    # compatibility helpers (tests / older code)
    @property
    def _cards(self) -> dict:
        return self.fx_editor.cards

    @property
    def add_fx(self):
        return self.fx_editor.add_fx

    @property
    def presets(self):
        return self.fx_editor.presets
