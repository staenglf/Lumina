"""Performance defaults and the app-wide settings that hold them (QSettings, not the project).

* Render rate: how often the engine renders the composition. 30 fps matches typical cameras and halves
  the GPU load against 60; frame-based effects (Trails, Delay RGB) are normalized to 60 fps so looks
  stay the same at every rate (see `u_rate` in the effect header).
* Preview refresh: maximum repaint rate of the in-app preview views (composition, preview, mapping
  editor). The projector output always shows every rendered frame.
* Composition size: default for new projects (each project stores its own size).
"""

from __future__ import annotations

from PySide6.QtCore import QSettings

RENDER_RATES = (24, 25, 30, 50, 60)
DEFAULT_RENDER_FPS = 30
PREVIEW_RATES = (15, 30, 60)
DEFAULT_PREVIEW_HZ = 30
DEFAULT_COMPOSITION_SIZE = (1280, 720)
COMPOSITION_PRESETS = ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (1024, 768))
REFERENCE_FPS = 60.0       # frame-based effect parameters are specified per 1/60 s

_RENDER_KEY = "performance/render_fps"
_PREVIEW_KEY = "performance/preview_hz"


def _int(key: str, default: int, allowed: tuple[int, ...]) -> int:
    try:
        value = int(QSettings().value(key, default))
    except (TypeError, ValueError):
        return default
    return value if value in allowed else default


def render_fps() -> int:
    return _int(_RENDER_KEY, DEFAULT_RENDER_FPS, RENDER_RATES)


def set_render_fps(fps: int) -> None:
    QSettings().setValue(_RENDER_KEY, int(fps))


def preview_hz() -> int:
    return _int(_PREVIEW_KEY, DEFAULT_PREVIEW_HZ, PREVIEW_RATES)


def set_preview_hz(hz: int) -> None:
    QSettings().setValue(_PREVIEW_KEY, int(hz))
