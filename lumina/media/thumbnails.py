"""Background thumbnail generation.

One still per item: videos a frame from 10 % into the clip, images (also animated
GIF/WebP) their first frame. The UI shows no animated previews (saves decoding).
"""

from __future__ import annotations

import logging

import numpy as np
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, QSize
from PySide6.QtGui import QImage, QImageReader

from lumina.media.item import MediaItem

log = logging.getLogger(__name__)

THUMB_SIZE = QSize(192, 108)
VIDEO_THUMB_FRAMES = 1     # one still per video (no animated previews: less decoding and memory)


def _fit_size(w: int, h: int, box: QSize) -> tuple[int, int]:
    if w <= 0 or h <= 0:
        return box.width(), box.height()
    k = min(box.width() / w, box.height() / h)
    return max(2, int(w * k) & ~1), max(2, int(h * k) & ~1)


def video_thumbnails(path: str, count: int = VIDEO_THUMB_FRAMES, box: QSize = THUMB_SIZE) -> list[QImage]:
    import av

    images: list[QImage] = []
    with av.open(path) as container:
        stream = container.streams.video[0]
        stream.codec_context.thread_type = "AUTO"
        tw, th = _fit_size(stream.codec_context.width, stream.codec_context.height, box)
        duration = 0.0
        if stream.duration is not None and stream.time_base is not None:
            duration = float(stream.duration * stream.time_base)
        elif container.duration:
            duration = container.duration / 1_000_000
        # a single still comes from 10 % in (skips black fade-ins); several are spread evenly
        times = ([duration * 0.1] if count == 1 else [duration * (i + 0.5) / count for i in range(count)]) \
            if duration > 0 else [0.0]
        for t in times:
            try:
                if t > 0:
                    container.seek(int(t / stream.time_base), stream=stream, backward=True)
                frame = None
                for frame in container.decode(stream):
                    if frame.time is None or frame.time >= t - 0.05:
                        break
                if frame is None:
                    continue
                arr = frame.reformat(width=tw, height=th, format="rgb24").to_ndarray()
                arr = np.ascontiguousarray(arr)
                img = QImage(arr.data, tw, th, arr.strides[0], QImage.Format.Format_RGB888).copy()
                images.append(img)
            except Exception as exc:  # noqa: BLE001
                log.debug("Thumbnail seek failed at %.2f in %s: %s", t, path, exc)
    return images


def image_thumbnails(path: str, max_frames: int = 1, box: QSize = THUMB_SIZE) -> list[QImage]:
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    images = []
    while len(images) < max_frames:
        img = reader.read()
        if img.isNull():
            break
        images.append(img.scaled(box, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        if not reader.supportsAnimation():
            break
    return images


class _Emitter(QObject):
    done = Signal(str, list)


class _ThumbJob(QRunnable):
    def __init__(self, item: MediaItem, emitter: _Emitter):
        super().__init__()
        self.item = item
        self.emitter = emitter

    def run(self):
        try:
            if self.item.is_video:
                imgs = video_thumbnails(self.item.path)
            else:
                imgs = image_thumbnails(self.item.path)
        except Exception as exc:  # noqa: BLE001
            log.warning("Thumbnail generation failed for %s: %s", self.item.path, exc)
            imgs = []
        self.emitter.done.emit(self.item.uid, imgs)


class ThumbnailService(QObject):
    """Generates and caches thumbnail frame lists per media id."""

    thumbnails_ready = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache: dict[str, list[QImage]] = {}
        self._pending: set[str] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._emitter = _Emitter()
        self._emitter.done.connect(self._on_done)

    def request(self, item: MediaItem) -> None:
        if item.uid in self._cache or item.uid in self._pending or not item.ok or item.is_live:
            return
        self._pending.add(item.uid)
        self._pool.start(_ThumbJob(item, self._emitter))

    def frames(self, uid: str) -> list[QImage]:
        return self._cache.get(uid, [])

    def first(self, uid: str) -> QImage | None:
        frames = self._cache.get(uid)
        return frames[0] if frames else None

    def set_live(self, uid: str, image: QImage) -> None:
        """Live inputs: replace the thumbnail with a current frame."""
        self._cache[uid] = [image]
        self.thumbnails_ready.emit(uid)

    def forget(self, uid: str) -> None:
        self._cache.pop(uid, None)

    def wait(self, msecs: int = -1) -> None:
        self._pool.waitForDone(msecs)

    def _on_done(self, uid: str, images: list) -> None:
        self._pending.discard(uid)
        self._cache[uid] = images
        self.thumbnails_ready.emit(uid)
