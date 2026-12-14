"""Persistent output configuration (which display, fullscreen, open/closed)."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class OutputConfig(QObject):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.screen_name: str = ""      # QScreen.name(); empty = auto (prefer a secondary display)
        self.fullscreen: bool = True
        self.active: bool = False       # output window open

    def update(self, **kwargs) -> None:
        dirty = False
        for k, v in kwargs.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            if getattr(self, k) != v:
                setattr(self, k, v)
                dirty = True
        if dirty:
            self.changed.emit()

    def to_dict(self) -> dict:
        return {"screen_name": self.screen_name, "fullscreen": self.fullscreen, "active": self.active}

    def load_dict(self, d: dict) -> None:
        self.update(screen_name=d.get("screen_name", ""), fullscreen=bool(d.get("fullscreen", True)),
                    active=bool(d.get("active", False)))
