"""Global A/B crossfader.

When engaged, every layer shows a mix of its clip in column A and its clip in
column B instead of its active clip: position 0 = A only, 0.5 = both, 1 = B
only. A layer without a clip in one of the columns fades that side to
transparent. Disengaged, the normal (launched) clips are shown.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QObject, Signal

CURVES = ("Linear", "Constant Power")


class Crossfader(QObject):
    changed = Signal(str)   # property name

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = False
        self.column_a = 0
        self.column_b = 1
        self.position = 0.0
        self.curve = "Linear"

    def set(self, prop: str, value) -> None:
        if prop == "enabled":
            value = bool(value)
        elif prop in ("column_a", "column_b"):
            value = max(0, int(value))
        elif prop == "position":
            value = min(max(float(value), 0.0), 1.0)
        elif prop == "curve":
            value = value if value in CURVES else "Linear"
        else:
            raise AttributeError(f"Crossfader has no property '{prop}'")
        if getattr(self, prop) != value:
            setattr(self, prop, value)
            self.changed.emit(prop)

    def get(self, prop: str):
        return getattr(self, prop)

    def weights(self, position: float | None = None) -> tuple[float, float]:
        """(weight A, weight B) for the current position and curve."""
        x = self.position if position is None else position
        if self.curve == "Constant Power":
            return math.cos(x * math.pi / 2), math.sin(x * math.pi / 2)
        return 1.0 - x, x

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "column_a": self.column_a, "column_b": self.column_b,
                "position": self.position, "curve": self.curve}

    def load_dict(self, d: dict) -> None:
        for k in ("enabled", "column_a", "column_b", "position", "curve"):
            if k in d:
                self.set(k, d[k])
