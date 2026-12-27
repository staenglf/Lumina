"""Audio mixer: mixes the audio of all playing sources into one output device.

Runs in its own QThread and pushes float32 stereo PCM into a QAudioSink. Each
source keeps an `audio_cursor` (timeline seconds) that advances by exactly the
number of samples consumed, so playback is gap-free. When the cursor drifts
from the source's video clock (pause, seek, decoder hiccup) it is re-synced.

Show safety: a watchdog in the audio thread reopens the output when the device disappears (USB interface
unplugged, HDMI audio gone), reports an error, stalls, or when Windows switches the default device. While
no device is available it retries every RETRY_S; video keeps running in any case.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from lumina.playback.audio_buffer import SAMPLE_RATE, CHANNELS

log = logging.getLogger(__name__)

BYTES_PER_FRAME = 4 * CHANNELS
DRIFT_TOLERANCE = 0.08
BUFFER_SECONDS = 0.12
RETRY_S = 2.0
STALL_S = 2.0          # sink accepts no data for this long -> reopen
WATCHDOG_MS = 500


class _AudioWorker(QObject):
    def __init__(self, engine: "AudioEngine"):
        super().__init__()
        self.engine = engine
        self.sink = None
        self.io = None
        self.timer = None
        self.watchdog = None
        self.devices = None
        self.device_id = b""
        self._next_retry = 0.0
        self._last_write = 0.0
        self._was_open = False
        self._stopping = False

    @Slot()
    def start(self):
        try:
            from PySide6.QtMultimedia import QMediaDevices
        except ImportError as exc:
            log.warning("Audio disabled (QtMultimedia unavailable: %s)", exc)
            self.engine._set_status("audio unavailable")
            return
        self.timer = QTimer()
        self.timer.setInterval(10)
        self.timer.timeout.connect(self.pump)
        self.timer.start()
        self.devices = QMediaDevices()
        self.devices.audioOutputsChanged.connect(self.check)
        self.watchdog = QTimer()
        self.watchdog.setInterval(WATCHDOG_MS)
        self.watchdog.timeout.connect(self.check)
        self.watchdog.start()
        self.open()

    def open(self) -> bool:
        from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        self.close_sink()
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self.engine._set_status("no audio output device – retrying")
            return False
        fmt = QAudioFormat()
        fmt.setSampleRate(SAMPLE_RATE)
        fmt.setChannelCount(CHANNELS)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Float)
        if not device.isFormatSupported(fmt):
            self.engine._set_status(f"{device.description()} does not support 48 kHz float stereo")
            return False
        sink = QAudioSink(device, fmt)
        sink.setBufferSize(int(SAMPLE_RATE * BUFFER_SECONDS) * BYTES_PER_FRAME)
        io = sink.start()
        if io is None:
            sink.stop()
            self.engine._set_status(f"cannot open {device.description()} – retrying")
            return False
        self.sink, self.io = sink, io
        self.device_id = bytes(device.id())
        self._last_write = time.monotonic()
        if self._was_open:
            self.engine.reconnects += 1
            log.info("Audio output reconnected: %s", device.description())
        else:
            log.info("Audio output: %s", device.description())
        self._was_open = True
        self.engine.device_name = device.description()
        self.engine._set_status(f"output: {device.description()}")
        return True

    def close_sink(self) -> None:
        if self.sink is not None:
            try:
                self.sink.stop()
                self.sink.deleteLater()
            except RuntimeError:
                pass
        self.sink = self.io = None

    @Slot()
    def check(self):
        """Watchdog: reopen on a lost / failed / stalled device or a new default device."""
        if self._stopping:
            return
        try:
            from PySide6.QtMultimedia import QMediaDevices
            now = time.monotonic()
            if self.sink is None:
                if now >= self._next_retry:
                    if not self.open():
                        self._next_retry = now + RETRY_S
                return
            reason = None
            default = QMediaDevices.defaultAudioOutput()
            if self.sink.error().name not in ("NoError", "UnderrunError"):   # enum type differs by Qt version
                reason = f"device error ({self.sink.error().name})"
            elif self.sink.state().name == "StoppedState":
                reason = "device stopped"
            elif not any(bytes(d.id()) == self.device_id for d in QMediaDevices.audioOutputs()):
                reason = "device disconnected"
            elif not default.isNull() and bytes(default.id()) != self.device_id:
                reason = f"default device changed to {default.description()}"
            elif now - self._last_write > STALL_S:
                reason = "device stalled"
            if reason:
                log.warning("Audio output: %s – reopening", reason)
                self.engine._set_status(f"{reason} – reconnecting")
                if not self.open():
                    self._next_retry = now + RETRY_S
        except Exception:  # noqa: BLE001  (the watchdog must keep running)
            log.exception("audio watchdog failed")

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
        if self.io.write(mix.tobytes()) > 0:
            self._last_write = time.monotonic()

    @Slot()
    def stop(self):
        self._stopping = True
        for t in (self.timer, self.watchdog):
            if t:
                t.stop()
        if self.devices is not None:
            try:
                self.devices.audioOutputsChanged.disconnect(self.check)
            except (RuntimeError, TypeError):
                pass
        self.close_sink()
        self.timer = self.watchdog = self.devices = None


class AudioEngine(QObject):
    status_changed = Signal(str)        # emitted from the audio thread (queued to the UI)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.status = "starting"
        self.device_name = ""
        self.reconnects = 0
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

    def _set_status(self, text: str) -> None:
        if text != self.status:
            self.status = text
            self.status_changed.emit(text)

    def run_in_audio_thread(self, fn) -> None:
        """Queue fn() on the audio thread (tests / diagnostics)."""
        QTimer.singleShot(0, self._worker, fn)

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
