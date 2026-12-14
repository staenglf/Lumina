"""Abstract media source interface.

A MediaSource produces frames over time. The render engine calls
`current_frame()` once per render tick from the GUI thread; implementations do
their heavy lifting (decoding) in background threads.

New input types (webcam, NDI, generative visuals, ...) implement this
interface and register a factory in lumina/playback/factory.py.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from lumina.playback.audio_buffer import AudioBuffer
from lumina.playback.frames import FrameData


class MediaSource(ABC):
    width: int = 0
    height: int = 0

    def __init__(self):
        self.volume: float = 1.0
        self.audio_cursor: float | None = None  # owned by the audio mixer

    @abstractmethod
    def current_frame(self) -> FrameData | None:
        """Frame to display now (may return the same frame repeatedly)."""

    @property
    def audio(self) -> AudioBuffer | None:
        return None

    # --- transport (no-ops for static sources) --------------------------
    def play(self) -> None: ...
    def pause(self) -> None: ...

    @property
    def playing(self) -> bool:
        return False

    @property
    def finished(self) -> bool:
        return False

    def seek(self, seconds: float) -> None: ...

    def set_loop(self, loop: bool) -> None: ...

    def timeline_position(self) -> float:
        """Monotonic position including loop repetitions (for audio sync)."""
        return 0.0

    def position(self) -> float:
        """Position inside the media (0..duration)."""
        return 0.0

    @property
    def duration(self) -> float:
        return 0.0

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.0, float(volume))

    # --- extensions (clip grid / live inputs) --------------------------------
    speed: float = 1.0
    share_key: str | None = None   # sources with the same key deliver the same frames (live inputs):
                                   # the renderer uploads such frames to the GPU only once
    live: bool = False             # camera / NDI: no transport, no duration

    def last_frame(self) -> FrameData | None:
        """The frame most recently returned by current_frame() without advancing (UI previews)."""
        return None

    def set_speed(self, speed: float) -> None:
        """Playback rate (1 = normal). Audio is muted while the speed differs from 1."""
        self.speed = float(speed)

    def close(self) -> None: ...
