"""External control: MIDI and OSC mappings, learn mode and dispatch.

Incoming messages arrive on backend threads (rtmidi callback, OSC server). Their
normalized value is published to the modulation engine immediately
(`midi:<key>` / `osc:<address>` sources, thread safe) and queued for the GUI
thread, where mappings are applied to session targets (see control/targets.py).

Message keys
------------
MIDI:  "cc/<channel>/<number>", "note/<channel>/<number>", "pb/<channel>"   (channel 1..16)
OSC:   the OSC address, e.g. "/my/fader"

Mapping modes
-------------
absolute  continuous value -> target range (min..max, optional invert)
toggle    rising edge flips a boolean target (buttons / notes)
trigger   rising edge fires an action (clip/column launch, tap, ...)
"""

from __future__ import annotations

import logging
import queue
from dataclasses import asdict, dataclass, field

from PySide6.QtCore import QObject, QTimer, Signal

from lumina.control.targets import resolve
from lumina.core.ids import new_id
from lumina.core.params import BOOL

log = logging.getLogger(__name__)

MIDI = "midi"
OSC = "osc"
MODES = ("absolute", "toggle", "trigger")


@dataclass
class ControlMapping:
    source: str                      # midi | osc
    key: str                         # message key (see module doc)
    target: str                      # parameter / action address
    mode: str = "absolute"
    min: float = 0.0
    max: float = 1.0
    invert: bool = False
    uid: str = field(default_factory=new_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ControlMapping":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


class ControlModel(QObject):
    """Settings and mappings for MIDI and OSC (saved in the project)."""

    changed = Signal()
    mappings_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.midi_enabled = True
        self.midi_inputs: list[str] = []          # port names; empty = all ports
        self.osc_enabled = False
        self.osc_in_port = 7000
        self.osc_out_enabled = False
        self.osc_out_host = "127.0.0.1"
        self.osc_out_port = 7001
        self.mappings: list[ControlMapping] = []

    SETTINGS = ("midi_enabled", "midi_inputs", "osc_enabled", "osc_in_port", "osc_out_enabled", "osc_out_host",
                "osc_out_port")

    def set(self, **kwargs) -> None:
        for k, v in kwargs.items():
            if k not in self.SETTINGS:
                raise KeyError(k)
            setattr(self, k, v)
        self.changed.emit()

    def add_mapping(self, m: ControlMapping) -> ControlMapping:
        # one mapping per (source, key, target)
        self.mappings = [x for x in self.mappings if not (x.source == m.source and x.key == m.key
                                                         and x.target == m.target)]
        self.mappings.append(m)
        self.mappings_changed.emit()
        return m

    def remove_mapping(self, uid: str) -> None:
        self.mappings = [m for m in self.mappings if m.uid != uid]
        self.mappings_changed.emit()

    def update_mapping(self, uid: str, **kwargs) -> None:
        for m in self.mappings:
            if m.uid == uid:
                for k, v in kwargs.items():
                    setattr(m, k, v)
        self.mappings_changed.emit()

    def for_target(self, target: str) -> list[ControlMapping]:
        return [m for m in self.mappings if m.target == target]

    def remove_targets(self, prefix: str) -> None:
        before = len(self.mappings)
        self.mappings = [m for m in self.mappings if not m.target.startswith(prefix)]
        if len(self.mappings) != before:
            self.mappings_changed.emit()

    def clear(self) -> None:
        self.load_dict({})

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.SETTINGS}
        d["mappings"] = [m.to_dict() for m in self.mappings]
        return d

    def load_dict(self, d: dict | None) -> None:
        d = d or {}
        defaults = {"midi_enabled": True, "midi_inputs": [], "osc_enabled": False, "osc_in_port": 7000,
                    "osc_out_enabled": False, "osc_out_host": "127.0.0.1", "osc_out_port": 7001}
        for k in self.SETTINGS:
            setattr(self, k, d.get(k, defaults[k]))
        self.mappings = [ControlMapping.from_dict(m) for m in d.get("mappings", [])]
        self.changed.emit()
        self.mappings_changed.emit()


def midi_key(msg: list[int]) -> tuple[str, float] | None:
    """(key, normalized value) of a raw MIDI message; None for unsupported messages."""
    if not msg:
        return None
    status = msg[0] & 0xF0
    ch = (msg[0] & 0x0F) + 1
    if status in (0x90, 0x80) and len(msg) >= 3:
        vel = msg[2] if status == 0x90 else 0
        return f"note/{ch}/{msg[1]}", vel / 127.0
    if status == 0xB0 and len(msg) >= 3:
        return f"cc/{ch}/{msg[1]}", msg[2] / 127.0
    if status == 0xE0 and len(msg) >= 3:
        return f"pb/{ch}", ((msg[2] << 7) | msg[1]) / 16383.0
    return None


def describe_key(source: str, key: str) -> str:
    if source == OSC:
        return f"OSC {key}"
    parts = key.split("/")
    if parts[0] == "cc":
        return f"MIDI CC {parts[2]} (ch {parts[1]})"
    if parts[0] == "note":
        return f"MIDI Note {parts[2]} (ch {parts[1]})"
    if parts[0] == "pb":
        return f"MIDI Pitch Bend (ch {parts[1]})"
    return key


class ControlManager(QObject):
    """Dispatches MIDI/OSC input to mappings and handles learn mode (GUI thread)."""

    message = Signal(str, str, float)          # source, key, value (for monitors)
    learned = Signal(object)                   # ControlMapping
    learn_changed = Signal(str)                # target address being learned ("" = off)
    status_changed = Signal()

    def __init__(self, session, modulation=None, parent=None):
        super().__init__(parent)
        self.session = session
        self.model: ControlModel = session.control
        self.modulation = modulation
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._last: dict[tuple[str, str], float] = {}
        self.learn_target = ""
        self.learn_options: dict = {}
        self.midi = None
        self.osc = None
        self._timer = QTimer(self)
        self._timer.setInterval(4)
        self._timer.timeout.connect(self.process)
        self._timer.start()
        self.model.changed.connect(self.apply)

    # --- backends ----------------------------------------------------------------
    def apply(self) -> None:
        from lumina.control.midi import MidiInput
        from lumina.control.osc import OscBridge
        if self.midi is None:
            self.midi = MidiInput(self.post)
        self.midi.open(self.model.midi_inputs if self.model.midi_enabled else None)
        if self.osc is None:
            self.osc = OscBridge(self, self.post)
        self.osc.configure(self.model)
        self.status_changed.emit()

    def shutdown(self) -> None:
        self._timer.stop()
        if self.midi:
            self.midi.close()
        if self.osc:
            self.osc.close()

    # --- input (any thread) ---------------------------------------------------------
    def post(self, source: str, key: str, value: float, args: tuple = ()) -> None:
        """Called from backend threads: publish to modulation now, queue for mapping."""
        if self.modulation is not None:
            self.modulation.set_control(f"{source}:{key}", value)
        self._queue.put((source, key, value, args))

    def inject_midi(self, msg: list[int]) -> None:
        """Feed a raw MIDI message (testing, virtual input)."""
        r = midi_key(msg)
        if r:
            self.post(MIDI, r[0], r[1])

    # --- GUI thread -------------------------------------------------------------
    def process(self) -> None:
        n = 0
        while n < 512:
            try:
                source, key, value, args = self._queue.get_nowait()
            except queue.Empty:
                break
            n += 1
            self._handle(source, key, value, args)

    def _handle(self, source: str, key: str, value: float, args: tuple) -> None:
        prev = self._last.get((source, key), 0.0)
        self._last[(source, key)] = value
        self.message.emit(source, key, value)
        if self.learn_target:
            if source == MIDI and key.startswith("note/") and value <= 0.0:
                return                                   # ignore note-off while learning
            self._finish_learn(source, key)
            return
        if source == OSC and self.osc is not None and self.osc.handle_builtin(key, value, args):
            return
        for m in self.model.mappings:
            if m.source == source and m.key == key:
                self.apply_mapping(m, value, prev)

    def apply_mapping(self, m: ControlMapping, value: float, prev: float = 0.0) -> None:
        target = resolve(self.session, m.target)
        if target is None:
            return
        v = 1.0 - value if m.invert else value
        rising = value > 0.5 >= prev
        if target.is_action or m.mode == "trigger":
            if rising:
                target.trigger() if target.is_action else target.set_normalized(m.max)
            return
        if m.mode == "toggle" or (target.spec is not None and target.spec.kind == BOOL and m.mode != "absolute"):
            if rising:
                target.set(not bool(target.get()))
            return
        target.set_normalized(m.min + (m.max - m.min) * v)

    # --- learn ------------------------------------------------------------------------
    def start_learn(self, target: str, **options) -> None:
        self.learn_target = target
        self.learn_options = options
        self.learn_changed.emit(target)

    def cancel_learn(self) -> None:
        self.learn_target = ""
        self.learn_changed.emit("")

    def _finish_learn(self, source: str, key: str) -> None:
        target = resolve(self.session, self.learn_target)
        if target is None:
            self.cancel_learn()
            return
        if target.is_action:
            mode = "trigger"
        elif source == MIDI and key.startswith("note/"):
            mode = "toggle" if target.spec is not None and target.spec.kind == BOOL else "trigger"
            if mode == "trigger":
                mode = "absolute"                            # velocity-sensitive control
        else:
            mode = "absolute"
        m = ControlMapping(source, key, self.learn_target, mode, **self.learn_options)
        self.model.add_mapping(m)
        self.learn_target = ""
        self.learn_changed.emit("")
        self.learned.emit(m)
        log.info("Learned %s -> %s", describe_key(source, key), m.target)
