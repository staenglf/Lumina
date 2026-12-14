"""Audio mixer: mixes the audio of all playing sources into one output device.

Runs in its own QThread and pushes float32 stereo PCM into a QAudioSink. Each
source keeps an `audio_cursor` (timeline seconds) that advances by exactly the
number of samples consumed, so playback is gap-free. When the cursor drifts
from the source's video clock (pause, seek, decoder hiccup) it is re-synced.
"""

from __future__ import annotations

import logging
import threading

import numpy as np
from PySide6.QtCore import QObject, QThread, QTimer, Slot

from lumina.playback.audio_buffer import SAMPLE_RATE, CHANNELS

log = logging.getLogger(__name__)

BYTES_PER_FRAME = 4 * CHANNELS
DRIFT_TOLERANCE = 0.08
BUFFER_SECONDS = 0.12


class _AudioWorker(QObject):
    def __init__(self, engine: "AudioEngine"):
        super().__init__()
        self.engine = engine
        self.sink = None
        self.io = None
        self.timer = None

    @Slot()
    def start(self):
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        except ImportError as exc:
            log.warning("Audio disabled (QtMultimedia unavailable: %s)", exc)
            return
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            log.warning("Audio disabled: no output device")
            return
        fmt = QAudioFormat()
        fmt.setSampleRate(SAMPLE_RATE)
        fmt.setChannelCount(CHANNELS)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
        if not device.isFormatSupported(fmt):
            log.warning("Audio device does not support 48kHz float stereo; audio disabled")
            return
        self.sink = QAudioSink(device, fmt)
        self.sink.setBufferSize(int(SAMPLE_RATE * BUFFER_SECONDS) * BYTES_PER_FRAME)
        self.io = self.sink.start()
        self.timer = QTimer()
        self.timer.setInterval(10)
        self.timer.timeout.connect(self.pump)
        self.timer.start()
        log.info("Audio output: %s", device.description())

    @Slot()
    def pump(self):
        if self.sink is None or self.io is None:
            return
        free = self.sink.bytesFree()
        frames = free // BYTES_PER_FRAME
        if frames < 256:
            return
        latency = (self.sink.bufferSize() - free) / (SAMPLE_RATE * BYTES_PER_FRAME)
        mix = self.engine.mix(frames, latency)
        self.io.write(mix.tobytes())

    @Slot()
    def stop(self):
        if self.timer:
            self.timer.stop()
        if self.sink:
            self.sink.stop()
        self.sink = self.io = self.timer = None


class AudioEngine(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._sources: list = []
        self.master_volume = 1.0
        self.analysis_tap = None        # callable(np.ndarray (frames, channels)) -> audio analysis
        self._taps: list = []           # further consumers of the mix (recording)
        self._thread = QThread()
        self._thread.setObjectName("audio")
        self._worker = _AudioWorker(self)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.start)

    def start(self) -> None:
        self._thread.start()

    def shutdown(self) -> None:
        if self._thread.isRunning():
            QTimer.singleShot(0, self._worker, self._worker.stop)
            self._thread.quit()
            self._thread.wait(2000)

    def add_source(self, source) -> None:
        if source.audio is None:
            return
        with self._lock:
            if source not in self._sources:
                self._sources.append(source)

    def remove_source(self, source) -> None:
        with self._lock:
            if source in self._sources:
                self._sources.remove(source)

    def add_tap(self, fn) -> None:
        """fn(block) is called from the audio thread with every mixed block (frames, 2) float32."""
        with self._lock:
            if fn not in self._taps:
                self._taps.append(fn)

    def remove_tap(self, fn) -> None:
        with self._lock:
            if fn in self._taps:
                self._taps.remove(fn)

    def mix(self, frames: int, latency: float = 0.0) -> np.ndarray:
        out = np.zeros((frames, CHANNELS), dtype=np.float32)
        with self._lock:
            sources = list(self._sources)
            taps = list(self._taps)
        for src in sources:
            buf = src.audio
            if buf is None or not src.playing or abs(getattr(src, "speed", 1.0) - 1.0) > 1e-3:
                src.audio_cursor = None
                continue
            target = src.timeline_position() + latency
            cursor = src.audio_cursor
            if cursor is None or abs(cursor - target) > DRIFT_TOLERANCE:
                cursor = target
            chunk = buf.read(cursor, frames)
            src.audio_cursor = cursor + frames / SAMPLE_RATE
            if src.volume > 0:
                out += chunk * src.volume
        out *= self.master_volume
        np.clip(out, -1.0, 1.0, out=out)
        for tap in ([self.analysis_tap] if self.analysis_tap is not None else []) + taps:
            try:
                tap(out)
            except Exception:  # noqa: BLE001  (taps must never break playback)
                log.exception("audio tap failed")
        return out
