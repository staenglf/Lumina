"""ModulationEngine: evaluates all modulators once per rendered frame.

Modulation never writes to the models: the stored ("base") values stay what
the user set, and the renderer asks `apply(address, base, spec)` for the value
to use this frame. MIDI / OSC controller values arrive through `set_control()`
and are available as sources (midi:..., osc:...).
"""

from __future__ import annotations

import threading
import time

from lumina.core.params import ParamSpec
from lumina.modulation import sources
from lumina.modulation.model import ModulationModel


class ModulationEngine:
    def __init__(self, model: ModulationModel, clock, analyzer=None):
        self.model = model
        self.clock = clock
        self.analyzer = analyzer            # AudioAnalyzer (optional)
        self._controls: dict[str, float] = {}
        self._lock = threading.Lock()
        self._outputs: dict[str, float] = {}   # modulator uid -> smoothed 0..1
        self._targets: set[str] = set()
        self._last = time.perf_counter()
        self.ctx: dict = {"beat": 0.0, "bpm": 120.0, "audio": {}, "controls": {}, "time": 0.0, "dt": 0.0}
        model.changed.connect(self._rebuild)
        self._rebuild()

    def _rebuild(self) -> None:
        self._targets = {m.target for m in self.model if m.enabled}
        alive = {m.uid for m in self.model}
        self._outputs = {k: v for k, v in self._outputs.items() if k in alive}

    # --- inputs ----------------------------------------------------------------
    def set_control(self, key: str, value: float) -> None:
        """Latest normalized value of a MIDI/OSC control (thread safe)."""
        with self._lock:
            self._controls[key] = min(max(float(value), 0.0), 1.0)

    def control_value(self, key: str) -> float:
        with self._lock:
            return self._controls.get(key, 0.0)

    def audio_levels(self) -> dict[str, float]:
        if self.analyzer is None:
            return {}
        return self.analyzer.levels()

    # --- per frame -------------------------------------------------------------
    def update(self, now: float | None = None) -> dict:
        now = time.perf_counter() if now is None else now
        dt = max(0.0, min(now - self._last, 0.25))
        self._last = now
        with self._lock:
            controls = dict(self._controls)
        ctx = {"beat": self.clock.beat(now), "bpm": self.clock.bpm, "audio": self.audio_levels(),
               "controls": controls, "time": now, "dt": dt}
        self.ctx = ctx
        for m in self.model:
            if not m.enabled:
                continue
            raw = sources.evaluate(m.source, ctx, m.division, m.phase)
            s = min(max(raw * m.gain, 0.0), 1.0)
            if m.invert:
                s = 1.0 - s
            prev = self._outputs.get(m.uid, s)
            k = min(max(m.smoothing, 0.0), 0.99)
            if k > 0 and dt > 0:
                # frame-rate independent one-pole low-pass (k is "per 1/60 s")
                alpha = 1.0 - k ** (dt * 60.0)
                s = prev + (s - prev) * alpha
            self._outputs[m.uid] = s
        return ctx

    def output(self, uid: str) -> float:
        return self._outputs.get(uid, 0.0)

    def has(self, address: str) -> bool:
        return address in self._targets

    def has_prefix(self, prefix: str) -> bool:
        return any(t.startswith(prefix) for t in self._targets)

    def apply(self, address: str, base, spec: ParamSpec):
        """Value of a parameter for this frame (base value if not modulated)."""
        if address not in self._targets or not spec.numeric or not spec.modulatable:
            return base
        t = spec.normalized(base)
        for m in self.model.for_target(address):
            if not m.enabled:
                continue
            s = self._outputs.get(m.uid, 0.0)
            if m.mode == "range":
                t = m.min + (m.max - m.min) * s
            else:
                t = t + m.amount * s
        if spec.kind in ("float", "int"):
            # allow add-modulation beyond the slider range only inside the spec limits
            return spec.coerce(spec.min + (spec.max - spec.min) * t)
        return spec.from_normalized(t)
