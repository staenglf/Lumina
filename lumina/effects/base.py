"""Effect definitions, registry and per-layer effect instances.

Writing an effect
-----------------
An effect is a GLSL function

    vec4 effect(sampler2D tex, vec2 uv)

that returns the processed color for texture coordinate `uv`. Every ParamSpec
becomes a uniform named `p_<name>` (float, int, bool->int, color->vec3,
choice->int). Built-in uniforms available to every effect:

    u_resolution (vec2, px), u_texel (vec2, 1/px), u_time (float, s), u_pass (int)
    u_beat (float, global BPM clock in beats), u_bpm (float)
    u_audio (vec4: bass, mids, highs, volume in 0..1), u_rand (float, new per frame)

Helper functions: luma(), rgb2hsv(), hsv2rgb(), hash12().
Effects needing multiple passes (e.g. separable blur) set `passes` > 1 and
branch on `u_pass`.

Advanced hooks (all optional):
  feedback      True -> `u_prev` holds this effect's output of the previous frame
                (trails, echo). State is kept per clip.
  history       N -> the renderer keeps the last N input frames; `prepare()` returns
                "_hist": [delay0, delay1, ...] (frames ago) which are bound to
                u_hist0, u_hist1, ... (`history_taps` samplers are declared).
  matte         True -> `u_matte` (sampler2D, red channel) holds the person mask of this clip's live input and
                `u_matte_state` is 1. It is 2 while the model delivers nothing (warming up, failed) and 0
                where no mask can exist (file clips, composition effects, thumbnails). An optional
                parameter "smoothing" blends the mask over time, "rate" limits the masks per second.
  uniforms      extra uniform declarations, e.g. ("float u_flash",)
  prepare       prepare(values, ctx) -> dict of extra uniform values, evaluated on the CPU
                every frame (ctx: time, dt, beat, bpm, audio, strobe_limit_hz, frame).
                Used for BPM-synced timing and safety limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from lumina.core.ids import new_id
from lumina.core.params import ParamSpec

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EffectDefinition:
    id: str
    name: str
    category: str
    glsl: str
    params: tuple[ParamSpec, ...] = ()
    passes: int = 1
    description: str = ""
    feedback: bool = False
    history: int = 0
    history_taps: int = 0
    matte: bool = False
    uniforms: tuple[str, ...] = ()
    prepare: Callable[[dict, dict], dict] | None = field(default=None, compare=False)

    def default_values(self) -> dict[str, Any]:
        return {p.name: p.default for p in self.params}

    def param(self, name: str) -> ParamSpec | None:
        return next((p for p in self.params if p.name == name), None)


_REGISTRY: dict[str, EffectDefinition] = {}


def register_effect(definition: EffectDefinition, replace: bool = False) -> EffectDefinition:
    if definition.id in _REGISTRY and not replace:
        raise ValueError(f"Effect id already registered: {definition.id}")
    _REGISTRY[definition.id] = definition
    return definition


def get_effect(effect_id: str) -> EffectDefinition | None:
    return _REGISTRY.get(effect_id)


def all_effects() -> list[EffectDefinition]:
    return list(_REGISTRY.values())


def effects_by_category() -> dict[str, list[EffectDefinition]]:
    cats: dict[str, list[EffectDefinition]] = {}
    for d in _REGISTRY.values():
        cats.setdefault(d.category, []).append(d)
    return cats


class EffectInstance:
    """An effect applied to a layer, with its own parameter values."""

    def __init__(self, effect_id: str, values: dict | None = None, enabled: bool = True, uid: str | None = None):
        self.uid = uid or new_id()
        self.effect_id = effect_id
        self.enabled = enabled
        definition = get_effect(effect_id)
        self.values: dict[str, Any] = definition.default_values() if definition else {}
        if values:
            for k, v in values.items():
                self.set_value(k, v)

    @property
    def definition(self) -> EffectDefinition | None:
        return get_effect(self.effect_id)

    @property
    def name(self) -> str:
        d = self.definition
        return d.name if d else f"Missing: {self.effect_id}"

    def set_value(self, name: str, value: Any) -> Any:
        d = self.definition
        spec = d.param(name) if d else None
        self.values[name] = spec.coerce(value) if spec else value
        return self.values[name]

    def reset(self) -> None:
        d = self.definition
        if d:
            self.values = d.default_values()

    def clone(self) -> "EffectInstance":
        return EffectInstance(self.effect_id, dict(self.values), self.enabled)

    def to_dict(self) -> dict:
        d = self.definition
        values = {}
        for k, v in self.values.items():
            spec = d.param(k) if d else None
            values[k] = spec.to_json(v) if spec else v
        return {"uid": self.uid, "effect": self.effect_id, "enabled": self.enabled, "values": values}

    @classmethod
    def from_dict(cls, data: dict, keep_uid: bool = True) -> "EffectInstance":
        if get_effect(data.get("effect", "")) is None:
            log.warning("Effect '%s' is not available (missing plugin?)", data.get("effect"))
        return cls(data["effect"], data.get("values"), data.get("enabled", True), data.get("uid") if keep_uid else None)
