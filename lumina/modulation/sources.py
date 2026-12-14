"""Modulation sources. Every source yields a value in 0..1 for the current frame.

Source ids
    lfo.sine | lfo.triangle | lfo.saw | lfo.ramp | lfo.square | lfo.random   BPM-synced LFOs
    beat                     1 on every division boundary, decaying quickly (also "tap")
    audio.bass | audio.mid | audio.high | audio.volume | audio.beat           audio analysis
    midi:<key>               last value of a MIDI controller, e.g. midi:cc/1/7 (channel 1, CC 7),
                             midi:note/1/36, midi:pb/1 (see control.manager.midi_key)
    osc:<address>            last float received on an OSC address (0..1)
"""

from __future__ import annotations

import math

from lumina.core.ids import new_id  # noqa: F401  (kept for plugin authors)
from lumina.sync.clock import DIVISIONS

LFO_SOURCES = {
    "lfo.sine": "LFO Sine", "lfo.triangle": "LFO Triangle", "lfo.saw": "LFO Saw Up",
    "lfo.ramp": "LFO Saw Down", "lfo.square": "LFO Square", "lfo.random": "LFO Random (S&H)",
}
BEAT_SOURCES = {"beat": "Beat Pulse", "tap": "Tap Tempo Pulse"}
AUDIO_SOURCES = {"audio.bass": "Audio Bass", "audio.mid": "Audio Mids", "audio.high": "Audio Highs",
                 "audio.volume": "Audio Volume", "audio.beat": "Audio Beat (onset)"}
FIXED_SOURCES = {**LFO_SOURCES, **BEAT_SOURCES, **AUDIO_SOURCES}
SYNCED = set(LFO_SOURCES) | set(BEAT_SOURCES)


def source_label(source: str) -> str:
    if source in FIXED_SOURCES:
        return FIXED_SOURCES[source]
    if source.startswith("midi:"):
        from lumina.control.manager import MIDI, describe_key
        return describe_key(MIDI, source[5:])
    if source.startswith("osc:"):
        return "OSC " + source[4:]
    return source


def _hash(n: float) -> float:
    return (math.sin(n * 12.9898 + 78.233) * 43758.5453) % 1.0


def evaluate(source: str, ctx: dict, division: str = "1/4", phase: float = 0.0) -> float:
    """ctx: beat (float), audio (dict band->0..1), controls (dict key->0..1)."""
    if source in SYNCED:
        length = DIVISIONS.get(division, 1.0)
        pos = ctx["beat"] / length + phase
        x = pos % 1.0
        if source == "lfo.sine":
            return 0.5 - 0.5 * math.cos(2 * math.pi * x)
        if source == "lfo.triangle":
            return 1.0 - abs(2.0 * x - 1.0)
        if source == "lfo.saw":
            return x
        if source == "lfo.ramp":
            return 1.0 - x
        if source == "lfo.square":
            return 1.0 if x < 0.5 else 0.0
        if source == "lfo.random":
            return _hash(math.floor(pos))
        # beat / tap: sharp attack, exponential decay over the period
        return math.exp(-x * 6.0)
    if source.startswith("audio."):
        return float(ctx["audio"].get(source[6:], 0.0))
    if source.startswith("midi:") or source.startswith("osc:"):
        return float(ctx["controls"].get(source, 0.0))
    return 0.0
