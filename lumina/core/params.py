"""Declarative parameter specifications.

Parameters describe *what* can be controlled (type, range, default). They are
used by effects to generate GLSL uniforms and UI controls automatically, and are
the foundation for future MIDI/OSC/automation mapping: every controllable value
has a spec with a normalized range.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

FLOAT = "float"
INT = "int"
BOOL = "bool"
COLOR = "color"
CHOICE = "choice"
FILE = "file"      # path to a resource file (e.g. a .cube LUT); the renderer loads it as a texture


@dataclass(frozen=True)
class ParamSpec:
    name: str
    label: str
    kind: str
    default: Any
    min: float = 0.0
    max: float = 1.0
    step: float = 0.01
    choices: tuple[str, ...] = ()
    suffix: str = ""
    file_filter: str = ""       # FILE params: dialog filter, e.g. "LUT (*.cube)"
    loader: str = ""            # FILE params: name of the texture loader (see render/resources.py)
    modulatable: bool = True    # can be driven by the modulation system (BPM, audio, MIDI, OSC)

    def coerce(self, value: Any) -> Any:
        """Clamp/convert a raw value into a valid value for this parameter."""
        try:
            if self.kind == FLOAT:
                return float(min(max(float(value), self.min), self.max))
            if self.kind == INT:
                return int(min(max(int(round(float(value))), self.min), self.max))
            if self.kind == BOOL:
                return bool(value)
            if self.kind == COLOR:
                r, g, b = (min(max(float(c), 0.0), 1.0) for c in value)
                return (r, g, b)
            if self.kind == CHOICE:
                idx = int(value)
                return idx if 0 <= idx < len(self.choices) else self.default
            if self.kind == FILE:
                return str(value or "")
        except (TypeError, ValueError):
            return self.default
        raise ValueError(f"Unknown parameter kind: {self.kind}")

    @property
    def numeric(self) -> bool:
        return self.kind in (FLOAT, INT, BOOL, CHOICE)

    def normalized(self, value: Any) -> float:
        """Map a value to 0..1 (sliders, MIDI/OSC feedback, modulation)."""
        if self.kind in (FLOAT, INT) and self.max > self.min:
            return (float(value) - self.min) / (self.max - self.min)
        if self.kind == BOOL:
            return 1.0 if value else 0.0
        if self.kind == CHOICE and len(self.choices) > 1:
            return int(value) / (len(self.choices) - 1)
        return 0.0

    def from_normalized(self, t: float) -> Any:
        t = min(max(float(t), 0.0), 1.0)
        if self.kind == BOOL:
            return t >= 0.5
        if self.kind == CHOICE:
            return self.coerce(round(t * (len(self.choices) - 1)))
        return self.coerce(self.min + (self.max - self.min) * t)

    def to_json(self, value: Any) -> Any:
        return list(value) if self.kind == COLOR else value


def FloatParam(name, label, default, min=0.0, max=1.0, step=0.01, suffix="") -> ParamSpec:
    return ParamSpec(name, label, FLOAT, float(default), float(min), float(max), step, suffix=suffix)


def IntParam(name, label, default, min=0, max=100, suffix="") -> ParamSpec:
    return ParamSpec(name, label, INT, int(default), min, max, 1, suffix=suffix)


def BoolParam(name, label, default=False) -> ParamSpec:
    return ParamSpec(name, label, BOOL, bool(default))


def ColorParam(name, label, default=(1.0, 1.0, 1.0)) -> ParamSpec:
    return ParamSpec(name, label, COLOR, tuple(default))


def ChoiceParam(name, label, choices, default=0) -> ParamSpec:
    return ParamSpec(name, label, CHOICE, int(default), choices=tuple(choices))


def FileParam(name, label, file_filter="All files (*)", loader="") -> ParamSpec:
    return ParamSpec(name, label, FILE, "", file_filter=file_filter, loader=loader, modulatable=False)
