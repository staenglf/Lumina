"""Shared live captures.

A live input (camera, capture card, NDI stream) is opened ONCE, no matter how
many clips/layers use it. The LiveHub keeps one capture per device key with a
reference count; every clip gets a lightweight LiveSourceView that returns the
capture's latest frame. Views share the same `share_key`, so the renderer
uploads each new frame to the GPU only once as well. Each clip still runs its
own effect chain and transform on top.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from lumina.playback.frames import FrameData
from lumina.playback.source import MediaSource

log = logging.getLogger(__name__)


class SharedCapture:
    """Base class for a device capture. Subclasses call `publish(frame)` from any thread."""

    def __init__(self, key: str):
        self.key = key
        self._lock = threading.Lock()
        self._latest: FrameData | None = None
        self.error: str | None = None
        self.width = 0
        self.height = 0
        self.frames_received = 0
        self.fps = 0.0

    def publish(self, frame: FrameData) -> None:
        with self._lock:
            self._latest = frame
            self.width, self.height = frame.width, frame.height
            self.frames_received += 1

    def latest(self) -> FrameData | None:
        with self._lock:
            return self._latest

    def start(self) -> None: ...

    def stop(self) -> None: ...


class LiveHub:
    """Reference-counted registry of running captures (one per device key).

    A kind can be registered with a linger time: when its last user lets go, the capture keeps running
    for that long before it is stopped. Switching columns back and forth (camera in column 1, not in
    column 2) then neither restarts the device nor stalls the GUI thread (QCamera.stop/start each block
    for 100-300 ms) and shows no black frames while it reopens.
    """

    def __init__(self):
        self._captures: dict[str, SharedCapture] = {}
        self._refs: dict[str, int] = {}
        self._factories: dict[str, Callable[[str, str], SharedCapture]] = {}
        self._linger: dict[str, float] = {}
        self._idle_since: dict[str, float] = {}      # key -> monotonic time the last user released it
        self._timer = None

    def register_kind(self, kind: str, factory: Callable[[str, str], SharedCapture],
                      linger_s: float = 0.0) -> None:
        """factory(key, device) -> SharedCapture (not yet started)."""
        self._factories[kind] = factory
        self._linger[kind] = float(linger_s)

    def acquire(self, kind: str, device: str) -> SharedCapture:
        key = f"{kind}:{device}"
        cap = self._captures.get(key)
        if cap is None:
            factory = self._factories.get(kind)
            if factory is None:
                raise ValueError(f"No live input support for '{kind}'")
            cap = factory(key, device)
            cap.start()
            self._captures[key] = cap
            self._refs[key] = 0
            log.info("Live input started: %s", key)
        self._idle_since.pop(key, None)
        self._refs[key] += 1
        return cap

    def release(self, key: str) -> None:
        if key not in self._refs:
            return
        self._refs[key] -= 1
        if self._refs[key] > 0:
            return
        self._refs[key] = 0
        linger = self._linger.get(key.split(":", 1)[0], 0.0)
        if linger > 0 and self._schedule_sweep():
            self._idle_since[key] = time.monotonic()
        else:
            self._stop(key)

    def _stop(self, key: str) -> None:
        cap = self._captures.pop(key, None)
        self._refs.pop(key, None)
        self._idle_since.pop(key, None)
        if cap is not None:
            try:
                cap.stop()
            except Exception:  # noqa: BLE001 - a failing device must not break the caller
                log.exception("Stopping live input %s failed", key)
            log.info("Live input stopped: %s", key)

    def _schedule_sweep(self) -> bool:
        """Start the idle sweep timer (needs a running Qt application; False -> stop right away)."""
        if self._timer is None:
            try:
                from PySide6.QtCore import QCoreApplication, QTimer
            except ImportError:
                return False
            if QCoreApplication.instance() is None:
                return False
            self._timer = QTimer()
            self._timer.setInterval(1000)
            self._timer.timeout.connect(self.sweep)
        if not self._timer.isActive():
            self._timer.start()
        return True

    def sweep(self, now: float | None = None) -> None:
        """Stop captures that have been unused for longer than their linger time."""
        now = time.monotonic() if now is None else now
        for key, since in list(self._idle_since.items()):
            if now - since >= self._linger.get(key.split(":", 1)[0], 0.0):
                self._stop(key)
        if not self._idle_since and self._timer is not None:
            self._timer.stop()

    def stop(self, key: str) -> None:
        """Stop a lingering capture now (no-op while clips still use it)."""
        if key in self._idle_since:
            self._stop(key)

    def running(self) -> dict[str, int]:
        """Captures in use, with their user count (lingering, unused captures are not listed)."""
        return {k: n for k, n in self._refs.items() if n > 0}

    def idle(self) -> list[str]:
        """Captures that still run without users, waiting for their linger time to run out."""
        return list(self._idle_since)

    def capture(self, key: str) -> SharedCapture | None:
        return self._captures.get(key)

    def shutdown(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        for cap in self._captures.values():
            try:
                cap.stop()
            except Exception:  # noqa: BLE001
                log.exception("Stopping live input %s failed", cap.key)
        self._captures.clear()
        self._refs.clear()
        self._idle_since.clear()


HUB = LiveHub()


class LiveSourceView(MediaSource):
    """MediaSource for one clip, backed by a shared capture."""

    live = True

    def __init__(self, hub: LiveHub, kind: str, device: str):
        super().__init__()
        self._hub = hub
        self._cap = hub.acquire(kind, device)
        self.share_key = self._cap.key
        self._closed = False

    @property
    def capture(self) -> SharedCapture:
        return self._cap

    @property
    def error(self) -> str | None:
        return self._cap.error

    @property
    def playing(self) -> bool:
        return True

    def current_frame(self) -> FrameData | None:
        frame = self._cap.latest()
        if frame is not None:
            self.width, self.height = frame.width, frame.height
        return frame

    def last_frame(self) -> FrameData | None:
        return self._cap.latest()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._hub.release(self.share_key)
