"""Layer model.

A layer is one row of the clip grid. It owns clips (one per column, sparse)
and mixes the *active* clip into the composition with its own opacity, blend
mode, visibility and volume. Switching the active clip can use a transition
(Cut, Crossfade, Fade to Black/White, Dissolve); during a transition the
previous clip keeps playing until the new one has fully taken over.

All scalar properties are set through `set(prop, value)`, which validates the
value and emits `changed(prop)`; controllers (MIDI, OSC, modulation) use the
same entry point.

Compatibility: projects and code from Lumina 0.1 treated a layer as "one
medium + effects". `media_id`, `fit_mode`, `loop` and the effect-chain API are
therefore still available on the layer and act on the active clip (a clip is
created on demand).
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QObject, Signal

from lumina.clips.clip import Clip, EffectChainMixin
from lumina.core.enums import BLEND_MODES, FIT, GLOBAL_TRANSITION, TRANSITIONS
from lumina.core.ids import new_id
from lumina.effects.base import EffectInstance


def _clamp01(v) -> float:
    return min(max(float(v), 0.0), 1.0)


_VALIDATORS = {
    "name": str,
    "opacity": _clamp01,
    "volume": _clamp01,
    "blend_mode": lambda v: v if v in BLEND_MODES else "Normal",
    "visible": bool,
    "muted": bool,
    "playing": bool,
    "transition": lambda v: v if v in TRANSITIONS or v == GLOBAL_TRANSITION else GLOBAL_TRANSITION,
    "transition_duration": lambda v: min(max(float(v), 0.0), 10.0),
}
# properties that live on the active clip (0.1 API)
_CLIP_PROPS = ("media_id", "fit_mode", "loop")


class Layer(EffectChainMixin, QObject):
    changed = Signal(str)                    # property name
    effects_changed = Signal()               # effect chain of the active clip changed
    effect_value_changed = Signal(str, str)  # effect uid, param name (active clip)
    clips_changed = Signal()                 # clips added / removed / moved
    active_changed = Signal()                # active clip switched (or cleared)
    live_changed = Signal()                  # set of clips that need a running source changed
    clip_launched = Signal(str)              # clip uid (for retrigger / synchronous start)

    PROPERTIES = tuple(_VALIDATORS)

    def __init__(self, name: str = "Layer", uid: str | None = None, parent=None):
        super().__init__(parent)
        self.uid = uid or new_id()
        self.name = name
        self.opacity = 1.0
        self.volume = 1.0
        self.blend_mode = "Normal"
        self.visible = True
        self.muted = False
        self.playing = True
        self.transition = GLOBAL_TRANSITION
        self.transition_duration = 0.5
        self.clips: dict[int, Clip] = {}
        self.active_column: int | None = None
        # runtime transition state (not saved)
        self.transition_from: Clip | None = None
        self.transition_start = 0.0
        self.transition_length = 0.0
        self.transition_kind = "Cut"
        self._forwarded: Clip | None = None
        self.deck = None   # LayerStack, set on insert (global transition defaults)

    # --- scalar properties ---------------------------------------------------
    def set(self, prop: str, value: Any) -> None:
        if prop in _CLIP_PROPS:
            if prop == "media_id" and self.active_clip is None:
                if not value:
                    return
                self._ensure_active_clip()
            self.active_clip.set(prop, value)
            return
        validator = _VALIDATORS.get(prop)
        if validator is None:
            raise AttributeError(f"Layer has no property '{prop}'")
        value = validator(value)
        if getattr(self, prop) != value:
            setattr(self, prop, value)
            self.changed.emit(prop)

    def get(self, prop: str) -> Any:
        return getattr(self, prop)

    # 0.1 compatibility: properties of the active clip
    @property
    def media_id(self) -> str | None:
        clip = self.active_clip
        return clip.media_id if clip else None

    @property
    def fit_mode(self) -> str:
        clip = self.active_clip
        return clip.fit_mode if clip else FIT

    @property
    def loop(self) -> bool:
        clip = self.active_clip
        return clip.loop if clip else True

    @property
    def effects(self) -> list[EffectInstance]:
        clip = self.active_clip
        return clip.effects if clip else []

    @effects.setter
    def effects(self, value: list[EffectInstance]) -> None:
        self._ensure_active_clip().effects = list(value)

    def add_effect(self, effect_id: str, index: int | None = None) -> EffectInstance:
        return self._ensure_active_clip().add_effect(effect_id, index)

    def set_effects(self, effects: list[EffectInstance]) -> None:
        self._ensure_active_clip().set_effects(effects)

    def remove_effect(self, uid: str) -> None:
        if self.active_clip:
            self.active_clip.remove_effect(uid)

    def move_effect(self, uid: str, delta: int) -> None:
        if self.active_clip:
            self.active_clip.move_effect(uid, delta)

    def set_effect_value(self, uid: str, name: str, value: Any) -> None:
        if self.active_clip:
            self.active_clip.set_effect_value(uid, name, value)

    def set_effect_enabled(self, uid: str, enabled: bool) -> None:
        if self.active_clip:
            self.active_clip.set_effect_enabled(uid, enabled)

    # --- clips -------------------------------------------------------------
    @property
    def active_clip(self) -> Clip | None:
        return self.clips.get(self.active_column) if self.active_column is not None else None

    def clip_at(self, column: int) -> Clip | None:
        return self.clips.get(column)

    def column_of(self, clip_uid: str) -> int | None:
        return next((c for c, clip in self.clips.items() if clip.uid == clip_uid), None)

    def first_free_column(self, start: int = 0) -> int:
        col = start
        while col in self.clips:
            col += 1
        return col

    def set_clip(self, column: int, clip: Clip | None) -> None:
        """Place a clip into a slot (replacing what was there). None empties the slot."""
        old = self.clips.get(column)
        if old is clip:
            return
        if clip is None:
            self.clips.pop(column, None)
        else:
            clip.setParent(self)
            self.clips[column] = clip
        if column == self.active_column:
            self._activate(column if clip is not None else None, transition=False)
        if old is not None and old is not clip and old is not self.transition_from:
            old.deleteLater()
        self.clips_changed.emit()

    def take_clip(self, column: int) -> Clip | None:
        """Remove a clip from its slot without deleting it (for moving between layers)."""
        clip = self.clips.pop(column, None)
        if clip is None:
            return None
        if column == self.active_column:
            self._activate(None, transition=False)
        self.clips_changed.emit()
        return clip

    def remove_clip(self, column: int) -> None:
        self.set_clip(column, None)

    def shift_columns(self, start: int, delta: int) -> None:
        """Move all clips at column >= start by delta (column insert/remove)."""
        moved = {}
        for col, clip in self.clips.items():
            moved[col + delta if col >= start else col] = clip
        self.clips = {c: clip for c, clip in moved.items() if c >= 0}
        if self.active_column is not None and self.active_column >= start:
            self.active_column += delta
            if self.active_column < 0:
                self.active_column = None
        self.clips_changed.emit()

    def _ensure_active_clip(self) -> Clip:
        if self.active_clip is None:
            col = self.first_free_column()
            self.set_clip(col, Clip())
            self._activate(col, transition=False)
        return self.active_clip

    # --- launching & transitions ---------------------------------------------
    def effective_transition(self) -> tuple[str, float]:
        if self.transition == GLOBAL_TRANSITION:
            deck = self.deck
            if deck is not None:
                return deck.transition, deck.transition_duration
            return "Cut", 0.0
        return self.transition, self.transition_duration

    def trigger(self, column: int, transition: bool = True, now: float | None = None) -> None:
        """Launch the clip in `column` (an empty slot clears the layer)."""
        clip = self.clips.get(column)
        if clip is None:
            self.clear(transition, now)
            return
        if column != self.active_column:
            self._activate(column, transition, now)
        self.clip_launched.emit(clip.uid)

    def clear(self, transition: bool = True, now: float | None = None) -> None:
        """Stop the active clip (the layer shows nothing)."""
        if self.active_column is not None:
            self._activate(None, transition, now)

    def _activate(self, column: int | None, transition: bool = True, now: float | None = None) -> None:
        previous = self.active_clip
        self.active_column = column
        new = self.active_clip
        kind, length = self.effective_transition()
        if transition and previous is not None and previous is not new and kind != "Cut" and length > 0:
            self.transition_from = previous
            self.transition_start = time.perf_counter() if now is None else now
            self.transition_length = length
            self.transition_kind = kind
        else:
            self.transition_from = None
        self._forward(new)
        self.active_changed.emit()
        self.changed.emit("media_id")
        self.effects_changed.emit()
        self.live_changed.emit()

    def transition_progress(self, now: float) -> float | None:
        """0..1 while a transition runs, else None."""
        if self.transition_from is None:
            return None
        if self.transition_length <= 0:
            return 1.0
        return min(max((now - self.transition_start) / self.transition_length, 0.0), 1.0)

    def update_transition(self, now: float) -> None:
        """Called every frame by the engine; ends finished transitions."""
        p = self.transition_progress(now)
        if p is not None and p >= 1.0:
            old = self.transition_from
            self.transition_from = None
            if old is not None and old not in self.clips.values():
                old.deleteLater()  # it was removed from the grid during the transition
            self.live_changed.emit()

    def live_clips(self) -> list[Clip]:
        """Clips that need a running source right now (active + outgoing transition)."""
        clips = []
        if self.active_clip is not None:
            clips.append(self.active_clip)
        if self.transition_from is not None and self.transition_from is not self.active_clip:
            clips.append(self.transition_from)
        return clips

    def _forward(self, clip: Clip | None) -> None:
        """Re-emit signals of the active clip on the layer (0.1 API listeners)."""
        old = self._forwarded
        if old is not None:
            for sig, slot in ((old.changed, self._on_clip_changed), (old.effects_changed, self.effects_changed.emit),
                              (old.effect_value_changed, self.effect_value_changed.emit)):
                try:
                    sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._forwarded = clip
        if clip is not None:
            clip.changed.connect(self._on_clip_changed)
            clip.effects_changed.connect(self.effects_changed.emit)
            clip.effect_value_changed.connect(self.effect_value_changed.emit)

    def _on_clip_changed(self, prop: str) -> None:
        if prop in _CLIP_PROPS:
            self.changed.emit(prop)

    # --- persistence ---------------------------------------------------
    def to_dict(self) -> dict:
        d = {p: getattr(self, p) for p in self.PROPERTIES}
        d["uid"] = self.uid
        d["clips"] = {str(col): clip.to_dict() for col, clip in sorted(self.clips.items())}
        d["active_column"] = self.active_column
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "Layer":
        layer = cls(data.get("name", "Layer"), data.get("uid"))
        for prop in cls.PROPERTIES:
            if prop in data:
                setattr(layer, prop, _VALIDATORS[prop](data[prop]))
        if "clips" in data:
            for col, cd in data["clips"].items():
                clip = Clip.from_dict(cd)
                clip.setParent(layer)
                layer.clips[int(col)] = clip
            active = data.get("active_column")
            layer.active_column = int(active) if active is not None and int(active) in layer.clips else None
        else:
            # Lumina 0.1 layer: one medium + effects -> one clip in column 1
            clip = Clip(data.get("media_id"))
            clip.setParent(layer)
            for prop in ("fit_mode", "loop"):
                if prop in data:
                    clip.set(prop, data[prop])
            clip.effects = [EffectInstance.from_dict(e) for e in data.get("effects", [])]
            if clip.media_id or clip.effects:
                layer.clips[0] = clip
                layer.active_column = 0
        layer._forward(layer.active_clip)
        return layer
