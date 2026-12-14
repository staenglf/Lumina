"""Global BPM clock with tap tempo.

The clock is purely time based: `beat(now)` is computed from the wall clock
(perf_counter), never by counting frames, so effects stay in sync regardless
of the render frame rate. Changing the tempo keeps the current beat phase
continuous; `resync()` puts beat 0 (the downbeat) at "now".
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal

MIN_BPM, MAX_BPM = 20.0, 300.0
TAP_RESET = 2.0        # seconds without tap -> new measurement
TAP_HISTORY = 8

# Musical divisions -> length in beats (quarter notes). Used by modulators and synced effects.
DIVISIONS: dict[str, float] = {
    "1/32": 0.125, "1/16": 0.25, "1/8": 0.5, "1/4": 1.0, "1/2": 2.0, "1/1": 4.0,
    "2 Beats": 2.0, "4 Beats": 4.0, "8 Beats": 8.0,
}
DIVISION_NAMES = tuple(DIVISIONS)


class BeatClock(QObject):
    changed = Signal()          # bpm / signature changed
    tapped = Signal()

    def __init__(self, bpm: float = 120.0, parent=None):
        super().__init__(parent)
        self.bpm = float(bpm)
        self.beats_per_bar = 4
        self._origin = time.perf_counter()
        self._taps: list[float] = []

    # --- time ------------------------------------------------------------
    def beat(self, now: float | None = None) -> float:
        now = time.perf_counter() if now is None else now
        return (now - self._origin) * self.bpm / 60.0

    def phase(self, length_beats: float = 1.0, now: float | None = None) -> float:
        """0..1 position inside a period of `length_beats` beats."""
        return (self.beat(now) / max(length_beats, 1e-6)) % 1.0

    def beat_length(self) -> float:
        return 60.0 / self.bpm

    # --- control -----------------------------------------------------------
    def set_bpm(self, bpm: float, now: float | None = None) -> None:
        bpm = min(max(float(bpm), MIN_BPM), MAX_BPM)
        if abs(bpm - self.bpm) < 1e-6:
            return
        now = time.perf_counter() if now is None else now
        b = self.beat(now)
        self.bpm = bpm
        self._origin = now - b * 60.0 / bpm   # keep the phase continuous
        self.changed.emit()

    def nudge(self, beats: float) -> None:
        """Shift the phase (positive = later)."""
        self._origin += beats * 60.0 / self.bpm

    def resync(self, now: float | None = None) -> None:
        self._origin = time.perf_counter() if now is None else now

    def tap(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        if self._taps and now - self._taps[-1] > TAP_RESET:
            self._taps.clear()
        self._taps.append(now)
        del self._taps[:-TAP_HISTORY]
        if len(self._taps) >= 2:
            intervals = [b - a for a, b in zip(self._taps, self._taps[1:])]
            self.bpm = min(max(60.0 / (sum(intervals) / len(intervals)), MIN_BPM), MAX_BPM)
            self.changed.emit()
        # the tap is a beat: align the phase to it
        self._origin = now - round(self.beat(now)) * 60.0 / self.bpm
        self.tapped.emit()

    def set_beats_per_bar(self, n: int) -> None:
        n = max(1, min(int(n), 16))
        if n != self.beats_per_bar:
            self.beats_per_bar = n
            self.changed.emit()

    def to_dict(self) -> dict:
        return {"bpm": round(self.bpm, 3), "beats_per_bar": self.beats_per_bar}

    def load_dict(self, d: dict) -> None:
        self.set_bpm(d.get("bpm", 120.0))
        self.set_beats_per_bar(d.get("beats_per_bar", 4))
        self.changed.emit()
