"""Timestamped audio sample buffer shared between a decoder thread and the audio mixer."""

from __future__ import annotations

import threading
from collections import deque

import numpy as np

SAMPLE_RATE = 48000
CHANNELS = 2


class AudioBuffer:
    """Holds float32 stereo chunks tagged with their timeline start time."""

    def __init__(self, max_seconds: float = 3.0):
        self._lock = threading.Lock()
        self._chunks: deque[tuple[float, np.ndarray]] = deque()
        self._max = max_seconds

    def push(self, start: float, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        with self._lock:
            self._chunks.append((start, samples))
            while self._chunks and self._end_locked() - self._chunks[0][0] > self._max:
                self._chunks.popleft()

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()

    def _end_locked(self) -> float:
        if not self._chunks:
            return 0.0
        start, data = self._chunks[-1]
        return start + len(data) / SAMPLE_RATE

    def ahead(self, position: float) -> float:
        """Seconds of audio buffered beyond `position`."""
        with self._lock:
            return self._end_locked() - position if self._chunks else 0.0

    def read(self, position: float, count: int) -> np.ndarray:
        """Return `count` frames starting at timeline `position` (silence where missing)."""
        out = np.zeros((count, CHANNELS), dtype=np.float32)
        end = position + count / SAMPLE_RATE
        with self._lock:
            while self._chunks:
                start, data = self._chunks[0]
                if start + len(data) / SAMPLE_RATE <= position:
                    self._chunks.popleft()
                else:
                    break
            for start, data in self._chunks:
                if start >= end:
                    break
                src0 = int(round((position - start) * SAMPLE_RATE))
                dst0 = 0
                if src0 < 0:
                    dst0, src0 = -src0, 0
                n = min(len(data) - src0, count - dst0)
                if n > 0:
                    out[dst0:dst0 + n] = data[src0:src0 + n]
        return out
