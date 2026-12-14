"""Inspect media files (type, resolution, duration, audio) without decoding them fully."""

from __future__ import annotations

import logging
from pathlib import Path

from lumina.media.item import MediaItem, VIDEO, IMAGE

log = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
SUPPORTED_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def file_dialog_filter() -> str:
    vids = " ".join(f"*{e}" for e in sorted(VIDEO_EXTENSIONS))
    imgs = " ".join(f"*{e}" for e in sorted(IMAGE_EXTENSIONS))
    return f"Media ({vids} {imgs});;Videos ({vids});;Images ({imgs});;All files (*)"


def probe(path: str | Path) -> MediaItem:
    path = Path(path)
    item = MediaItem(path=str(path.resolve()), name=path.stem)
    if not path.exists():
        item.missing = True
        item.error = "File not found"
        return item
    ext = path.suffix.lower()
    try:
        if ext in IMAGE_EXTENSIONS:
            _probe_image(item)
        else:
            _probe_video(item)
    except Exception as exc:  # noqa: BLE001 - report any decoder failure to the user
        log.warning("Could not probe %s: %s", path, exc)
        item.error = str(exc)
    return item


def _probe_image(item: MediaItem) -> None:
    from PySide6.QtGui import QImageReader

    reader = QImageReader(item.path)
    reader.setAutoTransform(True)
    size = reader.size()
    if not reader.canRead():
        raise ValueError(reader.errorString() or "Unreadable image")
    item.kind = IMAGE
    item.width, item.height = size.width(), size.height()
    count = reader.imageCount()
    item.animated = reader.supportsAnimation() and count != 1
    item.frame_count = max(count, 1)


def _probe_video(item: MediaItem) -> None:
    import av

    with av.open(item.path) as container:
        vstreams = container.streams.video
        if not vstreams:
            raise ValueError("No video stream")
        vs = vstreams[0]
        cc = vs.codec_context
        item.kind = VIDEO
        item.width, item.height = cc.width, cc.height
        item.fps = float(vs.average_rate) if vs.average_rate else 30.0
        if vs.duration is not None and vs.time_base is not None:
            item.duration = float(vs.duration * vs.time_base)
        elif container.duration is not None:
            item.duration = container.duration / 1_000_000
        item.frame_count = vs.frames or int(item.duration * item.fps)
        item.has_audio = bool(container.streams.audio)
        item.codec = cc.name
