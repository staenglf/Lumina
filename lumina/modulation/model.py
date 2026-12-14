"""Modulator model: connects one modulation source to one parameter address.

value flow per frame:
    raw = source (0..1)  ->  * gain ("reaction strength"), clamp  ->  invert?  ->  smoothing
    mode "add":   param = base + amount * s        (relative to the parameter's range)
    mode "range": param = min + (max - min) * s     (min/max as fraction of the range)

Several modulators may target the same parameter; they are applied in order.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from PySide6.QtCore import QObject, Signal

from lumina.core.ids import new_id
from lumina.sync.clock import DIVISIONS

MODES = ("add", "range")


@dataclass
class Modulator:
    target: str
    source: str = "lfo.sine"
    enabled: bool = True
    mode: str = "add"
    amount: float = 0.25       # add: -1..1 of the parameter range
    min: float = 0.0           # range: 0..1 of the parameter range
    max: float = 1.0
    gain: float = 1.0          # reaction strength
    smoothing: float = 0.0     # 0 = none .. 0.99 = very slow
    invert: bool = False
    division: str = "1/4"      # LFO / beat period (musical)
    phase: float = 0.0         # LFO phase offset 0..1
    uid: str = field(default_factory=new_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Modulator":
        known = set(cls.__dataclass_fields__)
        m = cls(**{k: v for k, v in d.items() if k in known})
        m.mode = m.mode if m.mode in MODES else "add"
        m.division = m.division if m.division in DIVISIONS else "1/4"
        return m


class ModulationModel(QObject):
    changed = Signal()            # list or any modulator changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mods: list[Modulator] = []

    def __iter__(self):
        return iter(list(self._mods))

    def __len__(self):
        return len(self._mods)

    def for_target(self, address: str) -> list[Modulator]:
        return [m for m in self._mods if m.target == address]

    def get(self, uid: str) -> Modulator | None:
        return next((m for m in self._mods if m.uid == uid), None)

    def add(self, mod: Modulator) -> Modulator:
        self._mods.append(mod)
        self.changed.emit()
        return mod

    def remove(self, uid: str) -> None:
        n = len(self._mods)
        self._mods = [m for m in self._mods if m.uid != uid]
        if len(self._mods) != n:
            self.changed.emit()

    def update(self, uid: str, **kwargs) -> None:
        m = self.get(uid)
        if m is None:
            return
        for k, v in kwargs.items():
            if not hasattr(m, k):
                raise AttributeError(k)
            setattr(m, k, v)
        self.changed.emit()

    def remove_targets(self, prefix: str) -> None:
        """Drop modulators whose target starts with prefix (e.g. a deleted clip)."""
        n = len(self._mods)
        self._mods = [m for m in self._mods if not m.target.startswith(prefix)]
        if len(self._mods) != n:
            self.changed.emit()

    def copy_targets(self, old_prefix: str, new_prefix: str) -> None:
        for m in [m for m in self._mods if m.target.startswith(old_prefix)]:
            d = m.to_dict()
            d.pop("uid")
            d["target"] = new_prefix + m.target[len(old_prefix):]
            self._mods.append(Modulator.from_dict(d))
        self.changed.emit()

    def clear(self) -> None:
        self._mods.clear()
        self.changed.emit()

    def to_list(self) -> list[dict]:
        return [m.to_dict() for m in self._mods]

    def load_list(self, entries: list[dict]) -> None:
        self._mods = [Modulator.from_dict(d) for d in entries or []]
        self.changed.emit()
