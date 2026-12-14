"""Still and animated (GIF/WebP) image source, decoded once into memory."""

from __future__ import annotations

import bisect

import numpy as np
from PySide6.QtGui import QImage, QImageReader

from lumina.playback.clock import PlaybackClock
from lumina.playback.frames import FrameData
from lumina.playback.source import MediaSource

MAX_ANIMATION_BYTES = 400 * 1024 * 1024


def qimage_to_rgba(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    arr = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return arr[:, : w * 4].reshape(h, w, 4).copy()


class ImageSource(MediaSource):
    def __init__(self, path: str, loop: bool = True):
        super().__init__()
        self.path = path
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        self._frames: list[FrameData] = []
        starts: list[float] = []
        t, total_bytes = 0.0, 0
        while True:
            img = reader.read()
            if img.isNull():
                break
            arr = qimage_to_rgba(img)
            delay = reader.nextImageDelay()
            self._frames.append(FrameData.from_rgba(arr, t))
            starts.append(t)
            t += (delay if delay > 0 else 100) / 1000.0
            total_bytes += arr.nbytes
            if not reader.supportsAnimation() or total_bytes > MAX_ANIMATION_BYTES:
                break
        if not self._frames:
            raise ValueError(reader.errorString() or f"Cannot read image {path}")
        self._starts = starts
        self._length = t
        self.width, self.height = self._frames[0].width, self._frames[0].height
        self._loop = loop
        self._clock = PlaybackClock()

    @property
    def animated(self) -> bool:
        return len(self._frames) > 1

    @property
    def duration(self) -> float:
        return self._length if self.animated else 0.0

    @property
    def playing(self) -> bool:
        return self._clock.running

    def play(self) -> None:
        self._clock.start()

    def pause(self) -> None:
        self._clock.pause()

    def set_speed(self, speed: float) -> None:
        self.speed = float(speed)
        self._clock.set_rate(speed)

    def set_loop(self, loop: bool) -> None:
        self._loop = loop

    def seek(self, seconds: float) -> None:
        self._clock.set(max(0.0, float(seconds)))

    def timeline_position(self) -> float:
        return self._clock.position()

    def position(self) -> float:
        if not self.animated:
            return 0.0
        pos = self._clock.position()
        return pos % self._length if self._loop else min(pos, self._length)

    def last_frame(self) -> FrameData:
        return self.current_frame()

    def current_frame(self) -> FrameData:
        if not self.animated:
            return self._frames[0]
        idx = bisect.bisect_right(self._starts, self.position()) - 1
        return self._frames[max(0, min(idx, len(self._frames) - 1))]
