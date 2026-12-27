"""Source factory registry.

Maps a media kind to a constructor. Future inputs (camera, NDI, generators)
register themselves here and are then usable by layers without touching the
render engine or UI:

    register_source_kind("camera", lambda item, **opts: CameraSource(item.path))
"""

from __future__ import annotations

from typing import Callable

from lumina.media.item import MediaItem, VIDEO, IMAGE
from lumina.playback.source import MediaSource

SourceFactory = Callable[..., MediaSource]
_FACTORIES: dict[str, SourceFactory] = {}


def register_source_kind(kind: str, factory: SourceFactory) -> None:
    _FACTORIES[kind] = factory


def create_source(item: MediaItem, **options) -> MediaSource:
    factory = _FACTORIES.get(item.kind)
    if factory is None:
        raise ValueError(f"No source registered for media kind '{item.kind}'")
    return factory(item, **options)


def _video_factory(item: MediaItem, loop: bool = True, with_audio: bool = True, **_) -> MediaSource:
    from lumina.playback.video_source import VideoFileSource
    return VideoFileSource(item.path, loop=loop, with_audio=with_audio)


def _image_factory(item: MediaItem, loop: bool = True, **_) -> MediaSource:
    from lumina.playback.image_source import ImageSource
    return ImageSource(item.path, loop=loop)


def _live_factory(item: MediaItem, **_) -> MediaSource:
    from lumina.inputs.live import HUB, LiveSourceView
    if item.kind == "camera":
        import lumina.inputs.camera  # noqa: F401  (registers the capture kind)
    elif item.kind == "ndi":
        import lumina.ndi.receiver  # noqa: F401
    elif item.kind == "gopro":
        import lumina.inputs.gopro  # noqa: F401
    elif item.kind == "folder":
        import lumina.inputs.folder  # noqa: F401
    view = LiveSourceView(HUB, item.kind, item.device)
    configure = getattr(view.capture, "configure", None)
    if configure is not None:
        configure(item.options)
    return view


register_source_kind(VIDEO, _video_factory)
register_source_kind(IMAGE, _image_factory)
register_source_kind("camera", _live_factory)
register_source_kind("ndi", _live_factory)
register_source_kind("gopro", _live_factory)
register_source_kind("folder", _live_factory)
