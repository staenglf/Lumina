"""Clip model.

A clip is one cell of the clip grid (layer x column). It combines

* a source (`media_id`: video, image, camera or NDI item of the media library),
* its own effect chain,
* optional mix effects (`mix_fx`): effects that run on the whole composition while this clip is
  the active clip of its layer (e.g. a color gradient that belongs to a multi-layer look),
* a transform (position / scale / rotation / anchor),
* opacity (multiplied with the layer opacity) and an optional blend-mode
  override (empty = use the layer's blend mode),
* playback settings (fit, loop, speed, retrigger).

Several clips may use the same source; each keeps its own settings. Clips are
pure state; the PlaybackManager opens sources for the clips that are live and
the RenderEngine draws them.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject, Signal

from lumina.clips.transform import TRANSFORM_SPECS, Transform
from lumina.core.enums import BLEND_MODES, FIT, FIT_MODES
from lumina.core.ids import new_id
from lumina.effects.base import EffectInstance

LAYER_BLEND = ""   # blend_mode value meaning "use the layer's blend mode"


def _clamp(lo, hi):
    return lambda v: min(max(float(v), lo), hi)


_VALIDATORS = {
    "name": str,
    "media_id": lambda v: v or None,
    "opacity": _clamp(0.0, 1.0),
    "blend_mode": lambda v: v if v in BLEND_MODES else LAYER_BLEND,
    "fit_mode": lambda v: v if v in FIT_MODES else FIT,
    "loop": bool,
    "speed": _clamp(0.05, 4.0),
    "retrigger": bool,
}


class EffectChainMixin:
    """Effect-chain editing API shared by clips (and forwarded by layers)."""

    effects: list[EffectInstance]

    def effect(self, uid: str) -> EffectInstance | None:
        return next((e for e in self.effects if e.uid == uid), None)

    def add_effect(self, effect_id: str, index: int | None = None) -> EffectInstance:
        inst = EffectInstance(effect_id)
        self.effects.insert(len(self.effects) if index is None else index, inst)
        self.effects_changed.emit()
        return inst

    def remove_effect(self, uid: str) -> None:
        self.effects = [e for e in self.effects if e.uid != uid]
        self.effects_changed.emit()

    def move_effect(self, uid: str, delta: int) -> None:
        idx = next((i for i, e in enumerate(self.effects) if e.uid == uid), None)
        if idx is None:
            return
        new = max(0, min(len(self.effects) - 1, idx + delta))
        if new != idx:
            self.effects.insert(new, self.effects.pop(idx))
            self.effects_changed.emit()

    def set_effect_value(self, uid: str, name: str, value: Any) -> None:
        inst = self.effect(uid)
        if inst is not None:
            inst.set_value(name, value)
            self.effect_value_changed.emit(uid, name)

    def set_effect_enabled(self, uid: str, enabled: bool) -> None:
        inst = self.effect(uid)
        if inst is not None and inst.enabled != enabled:
            inst.enabled = enabled
            self.effect_value_changed.emit(uid, "enabled")

    def set_effects(self, effects: list[EffectInstance]) -> None:
        self.effects = list(effects)
        self.effects_changed.emit()


class Clip(EffectChainMixin, QObject):
    changed = Signal(str)                    # property name ("transform" for any transform value)
    effects_changed = Signal()
    effect_value_changed = Signal(str, str)  # effect uid, param name

    PROPERTIES = tuple(_VALIDATORS)

    def __init__(self, media_id: str | None = None, name: str = "", uid: str | None = None, parent=None):
        super().__init__(parent)
        self.uid = uid or new_id()
        self.name = name
        self.media_id: str | None = media_id
        self.opacity = 1.0
        self.blend_mode = LAYER_BLEND
        self.fit_mode = FIT
        self.loop = True
        self.speed = 1.0
        self.retrigger = True
        self.transform = Transform()
        self.effects: list[EffectInstance] = []
        from lumina.effects.chain import EffectChain   # local import: chain.py imports this module
        self.mix_fx = EffectChain("Mix", self)

    # --- properties ------------------------------------------------------
    def set(self, prop: str, value: Any) -> None:
        if prop.startswith("transform."):
            self.set_transform(prop.split(".", 1)[1], value)
            return
        validator = _VALIDATORS.get(prop)
        if validator is None:
            raise AttributeError(f"Clip has no property '{prop}'")
        value = validator(value)
        if getattr(self, prop) != value:
            setattr(self, prop, value)
            self.changed.emit(prop)

    def get(self, prop: str) -> Any:
        if prop.startswith("transform."):
            return getattr(self.transform, prop.split(".", 1)[1])
        return getattr(self, prop)

    def set_transform(self, name: str, value: float) -> None:
        if name not in TRANSFORM_SPECS:
            raise AttributeError(f"Unknown transform parameter '{name}'")
        old = getattr(self.transform, name)
        if self.transform.set(name, value) != old:
            self.changed.emit("transform")

    def reset_transform(self) -> None:
        if not self.transform.is_identity():
            self.transform.reset()
            self.changed.emit("transform")

    def display_name(self, library=None) -> str:
        if self.name:
            return self.name
        item = library.get(self.media_id) if library is not None else None
        return item.name if item else "Empty"

    # --- copy / persistence --------------------------------------------------
    def copy(self) -> "Clip":
        """Deep copy with new uids (clip and effect instances)."""
        clip = Clip.from_dict(self.to_dict())
        clip.uid = new_id()
        clip.effects = [e.clone() for e in self.effects]
        clip.mix_fx.set_effects([e.clone() for e in self.mix_fx.effects])
        return clip

    def to_dict(self) -> dict:
        d = {p: getattr(self, p) for p in self.PROPERTIES}
        d["uid"] = self.uid
        d["transform"] = self.transform.to_dict()
        d["effects"] = [e.to_dict() for e in self.effects]
        if self.mix_fx.effects:
            d["mix_effects"] = self.mix_fx.to_list()
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "Clip":
        clip = cls(data.get("media_id"), data.get("name", ""), data.get("uid"))
        for prop in cls.PROPERTIES:
            if prop in data:
                setattr(clip, prop, _VALIDATORS[prop](data[prop]))
        clip.transform = Transform.from_dict(data.get("transform"))
        clip.effects = [EffectInstance.from_dict(e) for e in data.get("effects", [])]
        clip.mix_fx.effects = [EffectInstance.from_dict(e) for e in data.get("mix_effects", [])]
        return clip
