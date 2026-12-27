"""Audio analysis (FFT) for audio-reactive modulation.

Input is either the internal playback mix (tap in AudioEngine.mix) or an audio
input device (microphone, line in, virtual cable such as VB-Audio CABLE) via
QAudioSource. Samples go into a small ring buffer (thread-safe); `levels()`
runs one 2048-point FFT at most every 10 ms and returns, all in 0..1:

    bass   (20 - bass_max Hz)      mid (bass_max - high_min Hz)
    high   (high_min - 16 kHz)     volume (RMS)
    beat   onset pulse (bass energy jump), decays within ~0.15 s

Levels are dB-scaled; with auto gain every band is normalised to its recent
peak (slow decay), so quiet and loud material both use the full range.

Show safety: a watchdog reopens the input device when it disappears, fails or stops delivering samples,
and switches back to the chosen device when it is plugged in again (meanwhile the default input is used).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger(__name__)

FFT_SIZE = 2048
DEVICE_SILENT_S = 2.0     # an open input delivers no samples for this long -> reopen
DEVICE_RETRY_S = 2.0
BANDS = ("bass", "mid", "high", "volume")
INTERNAL = "internal"
DEVICE = "device"


@dataclass
class AudioSettings:
    source: str = INTERNAL          # internal | device
    device: str = ""                # device id (hex) or description
    device_name: str = ""
    gain: float = 1.0               # manual gain (0..8)
    auto_gain: bool = True
    bass_max: float = 250.0         # Hz
    high_min: float = 4000.0        # Hz
    release: float = 0.25           # s, fall time of the meters
    beat_sensitivity: float = 0.5   # 0..1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "AudioSettings":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


class AudioSettingsModel(QObject):
    """Session model for the analysis settings (saved in the project)."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = AudioSettings()

    def set(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self.settings, k, v)
        self.changed.emit()

    def to_dict(self) -> dict:
        return self.settings.to_dict()

    def load_dict(self, d: dict | None) -> None:
        self.settings = AudioSettings.from_dict(d)
        self.changed.emit()


class AudioAnalyzer(QObject):
    levels_changed = Signal()      # not emitted per frame; UI polls levels()
    status_changed = Signal(str)

    def __init__(self, model: AudioSettingsModel, audio_engine=None, parent=None):
        super().__init__(parent)
        self.model = model
        self.audio_engine = audio_engine
        self.sample_rate = 48000
        self._ring = np.zeros(FFT_SIZE * 2, np.float32)
        self._pos = 0
        self._lock = threading.Lock()
        self._window = np.hanning(FFT_SIZE).astype(np.float32)
        self._last_calc = 0.0
        self._last_t = time.perf_counter()
        self._levels = {"bass": 0.0, "mid": 0.0, "high": 0.0, "volume": 0.0, "beat": 0.0}
        self._peaks = {b: 1e-4 for b in BANDS}
        self._flux_avg = 0.0
        self._prev_bass = 0.0
        self._beat_time = -1.0
        self._last_feed = 0.0
        self.status = "off"
        # device capture
        self._source = None
        self._io = None
        self._fmt = None
        self._timer = QTimer(self)
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._read_device)
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(500)
        self._watchdog.timeout.connect(self._check_device)
        self._devices = None
        self._device_id = b""
        self._using_fallback = False
        self._last_data = 0.0
        self._next_retry = 0.0
        self._was_open = False
        self.reconnects = 0
        model.changed.connect(self.apply)

    # --- configuration -----------------------------------------------------
    def apply(self) -> None:
        s = self.model.settings
        self._stop_device()
        if self.audio_engine is not None:
            self.audio_engine.analysis_tap = self.feed if s.source == INTERNAL else None
        if s.source == INTERNAL:
            self._watchdog.stop()
            self.sample_rate = 48000
            self._set_status("internal mix" if self.audio_engine is not None else "internal mix (audio disabled)")
        else:
            self._was_open = False
            self._start_device(s.device)
            if self._devices is None:
                try:
                    from PySide6.QtMultimedia import QMediaDevices
                    self._devices = QMediaDevices(self)
                    self._devices.audioInputsChanged.connect(self._check_device)
                except ImportError:
                    pass
            self._watchdog.start()

    def _set_status(self, text: str) -> None:
        self.status = text
        self.status_changed.emit(text)

    @staticmethod
    def list_devices() -> list[tuple[str, str]]:
        """(id, description) of the audio input devices."""
        try:
            from PySide6.QtMultimedia import QMediaDevices
        except ImportError:
            return []
        return [(bytes(d.id()).hex(), d.description()) for d in QMediaDevices.audioInputs()]

    def _start_device(self, device_id: str) -> None:
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
        except ImportError:
            self._set_status("QtMultimedia unavailable")
            return
        devices = QMediaDevices.audioInputs()
        dev = next((d for d in devices if bytes(d.id()).hex() == device_id or d.description() == device_id), None)
        self._using_fallback = dev is None and bool(device_id)
        if dev is None:
            dev = QMediaDevices.defaultAudioInput()
        if dev is None or dev.isNull():
            self._set_status("no audio input device – retrying")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
        self._fmt = fmt
        self.sample_rate = fmt.sampleRate()
        self._source = QAudioSource(dev, fmt, self)
        self._source.setBufferSize(int(self.sample_rate * 0.05) * fmt.bytesPerFrame())
        self._io = self._source.start()
        if self._io is None:
            self._set_status(f"could not open {dev.description()}")
            self._source = None
            return
        self._timer.start()
        self._device_id = bytes(dev.id())
        self._last_data = time.monotonic()
        if self._was_open:
            self.reconnects += 1
            log.info("Audio analysis input reconnected: %s", dev.description())
        self._was_open = True
        self._set_status(f"input: {dev.description()}"
                         + (" (chosen device missing – using default)" if self._using_fallback else ""))
        log.info("Audio analysis input: %s (%d Hz, %d ch)", dev.description(), self.sample_rate, fmt.channelCount())

    def _stop_device(self) -> None:
        self._timer.stop()
        if self._source is not None:
            self._source.stop()
            self._source.deleteLater()
        self._source = self._io = None

    def _read_device(self) -> None:
        if self._io is None:
            return
        data = bytes(self._io.readAll())
        if not data:
            return
        self._last_data = time.monotonic()
        from PySide6.QtMultimedia import QAudioFormat
        f = self._fmt.sampleFormat()
        if f == QAudioFormat.SampleFormat.Float:
            arr = np.frombuffer(data, np.float32)
        elif f == QAudioFormat.SampleFormat.Int16:
            arr = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
        elif f == QAudioFormat.SampleFormat.Int32:
            arr = np.frombuffer(data, np.int32).astype(np.float32) / 2147483648.0
        else:
            arr = (np.frombuffer(data, np.uint8).astype(np.float32) - 128.0) / 128.0
        ch = max(1, self._fmt.channelCount())
        n = len(arr) // ch * ch
        self.feed(arr[:n].reshape(-1, ch))

    def _check_device(self) -> None:
        """Watchdog for the input device (GUI thread)."""
        s = self.model.settings
        if s.source == INTERNAL:
            return
        try:
            from PySide6.QtMultimedia import QMediaDevices
            now = time.monotonic()
            if self._source is None:
                if now >= self._next_retry:
                    self._start_device(s.device)
                    if self._source is None:
                        self._next_retry = now + DEVICE_RETRY_S
                return
            inputs = QMediaDevices.audioInputs()
            reason = None
            if self._source.error().name not in ("NoError", "UnderrunError"):   # enum type differs by Qt version
                reason = f"device error ({self._source.error().name})"
            elif self._source.state().name == "StoppedState":
                reason = "device stopped"
            elif not any(bytes(d.id()) == self._device_id for d in inputs):
                reason = "device disconnected"
            elif self._using_fallback and any(bytes(d.id()).hex() == s.device or d.description() == s.device
                                              for d in inputs):
                reason = "chosen device is back"
            elif now - self._last_data > DEVICE_SILENT_S:
                reason = "no samples"
            if reason:
                log.warning("Audio analysis input: %s – reopening", reason)
                self._stop_device()
                self._start_device(s.device)
                if self._source is None:
                    self._next_retry = now + DEVICE_RETRY_S
        except Exception:  # noqa: BLE001
            log.exception("audio input watchdog failed")

    def shutdown(self) -> None:
        self._watchdog.stop()
        self._stop_device()
        if self.audio_engine is not None:
            self.audio_engine.analysis_tap = None

    # --- samples ---------------------------------------------------------------
    def feed(self, samples: np.ndarray) -> None:
        """Thread-safe. samples: (n,) mono or (n, channels) float32 in -1..1."""
        mono = samples.mean(axis=1) if samples.ndim == 2 else samples
        mono = np.asarray(mono, np.float32)
        n = len(mono)
        if n == 0:
            return
        if n >= FFT_SIZE:
            mono, n = mono[-FFT_SIZE:], FFT_SIZE
        with self._lock:
            end = self._pos + n
            size = len(self._ring)
            if end <= size:
                self._ring[self._pos:end] = mono
            else:
                k = size - self._pos
                self._ring[self._pos:] = mono[:k]
                self._ring[:n - k] = mono[k:]
            self._pos = end % size
            self._last_feed = time.perf_counter()

    def _latest(self) -> np.ndarray:
        with self._lock:
            idx = (np.arange(FFT_SIZE) + self._pos - FFT_SIZE) % len(self._ring)
            return self._ring[idx]

    # --- analysis ----------------------------------------------------------------
    def levels(self) -> dict[str, float]:
        now = time.perf_counter()
        if now - self._last_calc < 0.01:
            return self._levels
        self._last_calc = now
        dt = min(0.2, now - self._last_t)
        self._last_t = now
        s = self.model.settings
        if now - self._last_feed > 0.5:              # no signal: fall to zero
            x = np.zeros(FFT_SIZE, np.float32)
        else:
            x = self._latest() * float(s.gain)
        spec = np.abs(np.fft.rfft(x * self._window)) / (FFT_SIZE / 4)
        freqs = np.fft.rfftfreq(FFT_SIZE, 1.0 / self.sample_rate)
        bass_max = max(40.0, float(s.bass_max))
        high_min = max(bass_max + 50.0, float(s.high_min))
        raw = {
            "bass": _band(spec, freqs, 20.0, bass_max),
            "mid": _band(spec, freqs, bass_max, high_min),
            "high": _band(spec, freqs, high_min, min(16000.0, self.sample_rate / 2)),
            "volume": float(np.sqrt(np.mean(x * x))) * 1.41,
        }
        fall = 1.0 - np.exp(-dt / max(0.01, float(s.release)))
        out = {}
        for band, v in raw.items():
            db = 20.0 * np.log10(max(v, 1e-6))
            lvl = np.clip((db + 60.0) / 60.0, 0.0, 1.0)        # -60 dB .. 0 dB -> 0..1
            if s.auto_gain:
                peak = self._peaks[band]
                peak = max(lvl, peak - dt * 0.05)               # peak decays ~5 %/s
                self._peaks[band] = max(peak, 0.15)
                lvl = np.clip((lvl - 0.15) / max(self._peaks[band] - 0.15, 0.05), 0.0, 1.0) if lvl > 0.15 else 0.0
            prev = self._levels.get(band, 0.0)
            out[band] = float(lvl if lvl > prev else prev + (lvl - prev) * fall)
        # onset detection on the bass band
        flux = max(0.0, raw["bass"] - self._prev_bass)
        self._prev_bass = raw["bass"]
        self._flux_avg += (flux - self._flux_avg) * min(1.0, dt * 2.0)
        threshold = self._flux_avg * (1.5 + 3.0 * (1.0 - float(s.beat_sensitivity))) + 1e-4
        if flux > threshold and out["bass"] > 0.3 and now - self._beat_time > 0.18:
            self._beat_time = now
        out["beat"] = float(max(0.0, 1.0 - (now - self._beat_time) / 0.15)) if self._beat_time > 0 else 0.0
        self._levels = out
        return out


def _band(spec: np.ndarray, freqs: np.ndarray, lo: float, hi: float) -> float:
    m = (freqs >= lo) & (freqs < hi)
    if not m.any():
        return 0.0
    return float(np.sqrt(np.sum(spec[m] ** 2)) / 1.22)     # a full-scale sine in the band -> ~1.0
