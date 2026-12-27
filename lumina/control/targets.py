"""Parameter addresses: one string names every controllable value or action.

Addresses are shared by the modulation system, MIDI and OSC mappings and the UI
("Modulate…", "MIDI Learn" context menus):

    layer:<uid>:opacity | volume | visible | muted | playing | blend_mode
    layer:<uid>:clear                       action
    layer:<uid>:launch:<column>             action (column index, 0 based)
    clip:<uid>:opacity | speed | loop | transform.<pos_x|pos_y|scale|...>
    clip:<uid>:launch                       action
    fx:<effect uid>:<param> | enabled
    column:<index>:launch                   action
    global:crossfader | crossfader_enabled | bpm | transition_duration
    global:tap | resync | clear_all         actions
    media:<uid>:crossfade | paused          folder player settings
    media:<uid>:skip                        action (folder player: next clip)

`resolve(session, address)` returns a Target with a ParamSpec (for scaling
normalized controller values), getter/setter, or a trigger for actions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from lumina.clips.transform import TRANSFORM_SPECS
from lumina.core.enums import BLEND_MODES
from lumina.core.params import BoolParam, ChoiceParam, FloatParam, ParamSpec

_LAYER_SPECS = {
    "opacity": FloatParam("opacity", "Opacity", 1.0),
    "volume": FloatParam("volume", "Volume", 1.0),
    "visible": BoolParam("visible", "Visible", True),
    "muted": BoolParam("muted", "Mute", False),
    "playing": BoolParam("playing", "Play", True),
    "blend_mode": ChoiceParam("blend_mode", "Blend Mode", BLEND_MODES),
}
_CLIP_SPECS = {
    "opacity": FloatParam("opacity", "Clip Opacity", 1.0),
    "speed": FloatParam("speed", "Speed", 1.0, 0.05, 4.0),
    "loop": BoolParam("loop", "Loop", True),
}
_GLOBAL_SPECS = {
    "crossfader": FloatParam("crossfader", "Crossfader", 0.0),
    "crossfader_enabled": BoolParam("crossfader_enabled", "Crossfader On", False),
    "bpm": FloatParam("bpm", "BPM", 120.0, 20.0, 300.0, 0.1),
    "transition_duration": FloatParam("transition_duration", "Transition Time", 0.0, 0.0, 10.0, 0.01, "s"),
}
GLOBAL_ACTIONS = {"tap": "Tap Tempo", "resync": "Resync Beat", "clear_all": "Clear All Layers"}
_FOLDER_SPECS = {
    "crossfade": FloatParam("crossfade", "Crossfade", 1.0, 0.0, 3.0, 0.05, "s"),
    "paused": BoolParam("paused", "Pause", False),
}


@dataclass
class Target:
    address: str
    label: str
    spec: ParamSpec | None = None              # None for actions
    getter: Callable[[], Any] | None = None
    setter: Callable[[Any], None] | None = None
    action: Callable[[], None] | None = None

    @property
    def is_action(self) -> bool:
        return self.action is not None

    def get(self) -> Any:
        return self.getter() if self.getter else None

    def set(self, value: Any) -> None:
        if self.setter:
            self.setter(value)

    def get_normalized(self) -> float:
        return self.spec.normalized(self.get()) if self.spec else 0.0

    def set_normalized(self, t: float) -> None:
        if self.spec:
            self.set(self.spec.from_normalized(t))

    def trigger(self) -> None:
        if self.action:
            self.action()


def resolve(session, address: str) -> Target | None:
    parts = address.split(":")
    try:
        kind = parts[0]
        if kind == "layer":
            return _layer_target(session, parts)
        if kind == "clip":
            return _clip_target(session, parts)
        if kind == "fx":
            return _fx_target(session, parts)
        if kind == "column":
            idx = int(parts[1])
            if parts[2] == "launch" and 0 <= idx < len(session.layers.columns):
                return Target(address, f"Launch {session.layers.columns[idx]}",
                              action=lambda: session.layers.launch_column(idx))
        if kind == "global":
            return _global_target(session, parts)
        if kind == "media":
            return _media_target(session, parts)
    except (IndexError, ValueError):
        return None
    return None


def _layer_target(session, parts) -> Target | None:
    layer = session.layers.get(parts[1])
    if layer is None:
        return None
    name = parts[2]
    address = ":".join(parts)
    if name == "clear":
        return Target(address, f"{layer.name}: Clear", action=layer.clear)
    if name == "launch":
        col = int(parts[3])
        return Target(address, f"{layer.name}: Launch clip {col + 1}", action=lambda: layer.trigger(col))
    spec = _LAYER_SPECS.get(name)
    if spec is None:
        return None
    if name == "blend_mode":
        return Target(address, f"{layer.name}: {spec.label}", spec,
                      lambda: BLEND_MODES.index(layer.blend_mode),
                      lambda v: layer.set("blend_mode", BLEND_MODES[int(v)]))
    return Target(address, f"{layer.name}: {spec.label}", spec, lambda: getattr(layer, name),
                  lambda v: layer.set(name, v))


def _clip_target(session, parts) -> Target | None:
    found = session.layers.find_clip(parts[1])
    if found is None:
        return None
    layer, col = found
    clip = layer.clips[col]
    name = parts[2]
    address = ":".join(parts)
    title = f"{layer.name}/{clip.display_name(session.media)}"
    if name == "launch":
        return Target(address, f"{title}: Launch", action=lambda: layer.trigger(col))
    if name.startswith("transform."):
        spec = TRANSFORM_SPECS.get(name.split(".", 1)[1])
    else:
        spec = _CLIP_SPECS.get(name)
    if spec is None:
        return None
    return Target(address, f"{title}: {spec.label}", spec, lambda: clip.get(name), lambda v: clip.set(name, v))


def _fx_target(session, parts) -> Target | None:
    uid, pname = parts[1], parts[2]
    chains = []
    for layer, col, clip in session.layers.all_clips():
        chains.append((f"{layer.name}/{clip.display_name(session.media)}", clip))
        chains.append((f"{layer.name}/{clip.display_name(session.media)} Mix FX", clip.mix_fx))
    master = getattr(session, "master_fx", None)
    if master is not None:
        chains.append(("Composition FX", master))
    for owner, clip in chains:
        inst = clip.effect(uid)
        if inst is None:
            continue
        address = ":".join(parts)
        title = f"{owner}: {inst.name}"
        if pname == "enabled":
            return Target(address, f"{title} On", BoolParam("enabled", "Enabled", True),
                          lambda: inst.enabled, lambda v: clip.set_effect_enabled(uid, bool(v)))
        spec = inst.definition.param(pname) if inst.definition else None
        if spec is None or not spec.numeric:
            return None
        return Target(address, f"{title} {spec.label}", spec, lambda: inst.values.get(pname, spec.default),
                      lambda v: clip.set_effect_value(uid, pname, v))
    return None


def _global_target(session, parts) -> Target | None:
    name = parts[1]
    address = ":".join(parts)
    if name in GLOBAL_ACTIONS:
        action = {"tap": session.clock.tap, "resync": session.clock.resync,
                  "clear_all": session.layers.clear_all}[name]
        return Target(address, GLOBAL_ACTIONS[name], action=action)
    spec = _GLOBAL_SPECS.get(name)
    if spec is None:
        return None
    xf = session.crossfader
    get_set = {
        "crossfader": (lambda: xf.position, lambda v: xf.set("position", v)),
        "crossfader_enabled": (lambda: xf.enabled, lambda v: xf.set("enabled", v)),
        "bpm": (lambda: session.clock.bpm, session.clock.set_bpm),
        "transition_duration": (lambda: session.layers.transition_duration,
                                lambda v: session.layers.set_transition(duration=v)),
    }[name]
    return Target(address, spec.label, spec, *get_set)


def _media_target(session, parts) -> Target | None:
    item = session.media.get(parts[1])
    if item is None or item.kind != "folder":
        return None
    name = parts[2]
    address = ":".join(parts)
    if name == "skip":
        return Target(address, f"{item.name}: Skip", action=lambda: session.media.request_action(item.uid, "skip"))
    spec = _FOLDER_SPECS.get(name)
    if spec is None:
        return None
    from lumina.inputs.folder import DEFAULTS
    return Target(address, f"{item.name}: {spec.label}", spec,
                  lambda: item.options.get(name, DEFAULTS[name]),
                  lambda v: session.media.set_options(item.uid, **{name: v}))


def global_targets(session) -> list[Target]:
    """Fixed targets offered in mapping UIs."""
    out = [resolve(session, f"global:{n}") for n in list(_GLOBAL_SPECS) + list(GLOBAL_ACTIONS)]
    out += [resolve(session, f"column:{i}:launch") for i in range(len(session.layers.columns))]
    for item in session.media:
        if item.kind == "folder":
            out += [resolve(session, f"media:{item.uid}:{n}") for n in ("skip", "paused", "crossfade")]
    return [t for t in out if t is not None]
