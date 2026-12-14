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
    """Reference-counted registry of running captures (one per device key)."""

    def __init__(self):
        self._captures: dict[str, SharedCapture] = {}
        self._refs: dict[str, int] = {}
        self._factories: dict[str, Callable[[str, str], SharedCapture]] = {}

    def register_kind(self, kind: str, factory: Callable[[str, str], SharedCapture]) -> None:
        """factory(key, device) -> SharedCapture (not yet started)."""
        self._factories[kind] = factory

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
        self._refs[key] += 1
        return cap

    def release(self, key: str) -> None:
        if key not in self._refs:
            return
        self._refs[key] -= 1
        if self._refs[key] <= 0:
            cap = self._captures.pop(key)
            self._refs.pop(key)
            cap.stop()
            log.info("Live input stopped: %s", key)

    def running(self) -> dict[str, int]:
        return dict(self._refs)

    def capture(self, key: str) -> SharedCapture | None:
        return self._captures.get(key)

    def shutdown(self) -> None:
        for cap in self._captures.values():
            cap.stop()
        self._captures.clear()
        self._refs.clear()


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
