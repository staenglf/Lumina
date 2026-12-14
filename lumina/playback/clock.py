"""Thread-safe playback clock (pausable, seekable, variable rate, monotonic wall-clock based)."""

import threading
import time


class PlaybackClock:
    def __init__(self, position: float = 0.0):
        self._lock = threading.Lock()
        self._base_pos = position
        self._base_wall: float | None = None  # None = paused
        self.rate = 1.0

    def position(self) -> float:
        with self._lock:
            if self._base_wall is None:
                return self._base_pos
            return self._base_pos + (time.perf_counter() - self._base_wall) * self.rate

    def set_rate(self, rate: float) -> None:
        with self._lock:
            if self._base_wall is not None:
                now = time.perf_counter()
                self._base_pos += (now - self._base_wall) * self.rate
                self._base_wall = now
            self.rate = max(0.01, float(rate))

    @property
    def running(self) -> bool:
        return self._base_wall is not None

    def start(self) -> None:
        with self._lock:
            if self._base_wall is None:
                self._base_wall = time.perf_counter()

    def pause(self) -> None:
        with self._lock:
            if self._base_wall is not None:
                self._base_pos += (time.perf_counter() - self._base_wall) * self.rate
                self._base_wall = None

    def set(self, position: float) -> None:
        with self._lock:
            self._base_pos = position
            if self._base_wall is not None:
                self._base_wall = time.perf_counter()
