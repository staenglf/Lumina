"""Stand-alone effect chain model, used for the composition (master) effects.

Composition effects run on the finished mix of all layers, before mapping and
output. They make looks possible that need several layers first and a color
treatment afterwards (e.g. blur layer + edge layer blended with Negate, then a
Gradient Map over the result). The chain has the same editing API as a clip
(EffectChainMixin), so the inspector's effect cards, presets, modulation and
MIDI/OSC learn work unchanged.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from lumina.clips.clip import EffectChainMixin
from lumina.effects.base import EffectInstance


class EffectChain(EffectChainMixin, QObject):
    effects_changed = Signal()
    effect_value_changed = Signal(str, str)   # effect uid, param name

    def __init__(self, name: str = "Composition", parent=None):
        super().__init__(parent)
        self.name = name
        self.effects: list[EffectInstance] = []

    def display_name(self, library=None) -> str:
        return self.name

    def to_list(self) -> list[dict]:
        return [e.to_dict() for e in self.effects]

    def load_list(self, data: list | None) -> None:
        self.effects = [EffectInstance.from_dict(d) for d in (data or [])]
        self.effects_changed.emit()

    def clear(self) -> None:
        if self.effects:
            self.effects = []
            self.effects_changed.emit()
