"""MediaItem: metadata record for an imported file."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict

from lumina.core.ids import new_id

VIDEO = "video"
IMAGE = "image"
CAMERA = "camera"     # webcam / USB camera / capture card (device = Media Foundation id)
NDI = "ndi"           # NDI stream (device = NDI source name "MACHINE (Stream)")
GOPRO = "gopro"       # GoPro over WLAN (device = camera IP, see lumina/inputs/gopro.py)
FOLDER = "folder"     # folder player: random endless playback of all videos in a folder (device = folder path)
LIVE_KINDS = (CAMERA, NDI, GOPRO, FOLDER)


@dataclass
class MediaItem:
    path: str
    name: str
    kind: str = VIDEO
    uid: str = field(default_factory=new_id)
    width: int = 0
    height: int = 0
    duration: float = 0.0
    fps: float = 0.0
    frame_count: int = 0
    has_audio: bool = False
    animated: bool = False
    codec: str = ""
    missing: bool = False
    error: str = ""
    device: str = ""          # live inputs: device id / NDI source name
    options: dict = field(default_factory=dict)   # per-input settings (folder player, see inputs/folder.py)

    @property
    def is_live(self) -> bool:
        return self.kind in LIVE_KINDS

    @property
    def ok(self) -> bool:
        return not self.missing and not self.error

    @property
    def is_video(self) -> bool:
        return self.kind == VIDEO

    def describe(self) -> str:
        if self.kind == CAMERA:
            return "Live camera" + (f" · {self.width}×{self.height}" if self.width else "")
        if self.kind == NDI:
            return "NDI stream" + (f" · {self.width}×{self.height}" if self.width else "")
        if self.kind == GOPRO:
            return "GoPro (WLAN)" + (f" · {self.width}×{self.height}" if self.width else "")
        if self.kind == FOLDER:
            return f"Folder player · {self.device}"
        parts = [f"{self.width}×{self.height}"]
        if self.is_video:
            parts.append(f"{self.duration:.1f}s @ {self.fps:.0f}fps")
            if self.has_audio:
                parts.append("audio")
        elif self.animated:
            parts.append(f"animated ({self.frame_count} frames)")
        return " · ".join(parts)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "MediaItem":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})
