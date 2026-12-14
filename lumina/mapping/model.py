"""MappingModel: list of surfaces for the output canvas, with selection and undo."""

from __future__ import annotations

import json

from PySide6.QtCore import QObject, Signal

from lumina.mapping.surface import Surface, COMPOSITION

UNDO_LIMIT = 100


class MappingModel(QObject):
    surfaces_changed = Signal()        # added / removed / reordered
    surface_changed = Signal(str)      # geometry or properties of one surface
    current_changed = Signal(object)   # Surface | None
    settings_changed = Signal()        # enabled / test pattern / canvas size

    def __init__(self, parent=None):
        super().__init__(parent)
        self._surfaces: list[Surface] = []
        self._current: str | None = None
        self.enabled = True
        self.test_pattern = False
        self.canvas_size: tuple[int, int] = (1920, 1080)
        self._undo: list[str] = []
        self._redo: list[str] = []

    # --- queries -----------------------------------------------------------
    @property
    def surfaces(self) -> list[Surface]:
        return list(self._surfaces)

    def __len__(self):
        return len(self._surfaces)

    def get(self, uid: str | None) -> Surface | None:
        return next((s for s in self._surfaces if s.uid == uid), None) if uid else None

    @property
    def current(self) -> Surface | None:
        return self.get(self._current)

    def next_name(self) -> str:
        names = {s.name for s in self._surfaces}
        n = len(self._surfaces) + 1
        while f"Surface {n}" in names:
            n += 1
        return f"Surface {n}"

    def uses_layer(self, layer_id: str) -> bool:
        return any(s.source == layer_id for s in self._surfaces)

    # --- mutation ----------------------------------------------------------
    def add(self, surface: Surface, select: bool = True) -> Surface:
        self._surfaces.append(surface)
        self.surfaces_changed.emit()
        if select:
            self.set_current(surface.uid)
        return surface

    def remove(self, uid: str) -> None:
        idx = next((i for i, s in enumerate(self._surfaces) if s.uid == uid), -1)
        if idx < 0:
            return
        self._surfaces.pop(idx)
        self.surfaces_changed.emit()
        if self._current == uid:
            self.set_current(self._surfaces[min(idx, len(self._surfaces) - 1)].uid if self._surfaces else None)

    def duplicate(self, uid: str, offset: float = 0.02) -> Surface | None:
        src = self.get(uid)
        if src is None:
            return None
        dup = src.copy(name=f"{src.name} copy")
        dup.translate(offset, offset)
        return self.add(dup)

    def move(self, uid: str, delta: int) -> None:
        idx = next((i for i, s in enumerate(self._surfaces) if s.uid == uid), -1)
        new = max(0, min(len(self._surfaces) - 1, idx + delta))
        if idx >= 0 and new != idx:
            self._surfaces.insert(new, self._surfaces.pop(idx))
            self.surfaces_changed.emit()

    def notify(self, uid: str) -> None:
        """Call after modifying a surface in place."""
        self.surface_changed.emit(uid)

    def set_property(self, uid: str, prop: str, value) -> None:
        s = self.get(uid)
        if s is not None and getattr(s, prop) != value:
            setattr(s, prop, value)
            self.surface_changed.emit(uid)

    def set_current(self, uid: str | None) -> None:
        if uid != self._current:
            self._current = uid
            self.current_changed.emit(self.get(uid))

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.settings_changed.emit()

    def set_test_pattern(self, on: bool) -> None:
        self.test_pattern = on
        self.settings_changed.emit()

    def set_canvas_size(self, size: tuple[int, int]) -> None:
        size = (max(16, int(size[0])), max(16, int(size[1])))
        if size != self.canvas_size:
            self.canvas_size = size
            self.settings_changed.emit()

    def detach_layer(self, layer_id: str) -> None:
        for s in self._surfaces:
            if s.source == layer_id:
                s.source = COMPOSITION
                self.surface_changed.emit(s.uid)

    def clear(self) -> None:
        self._surfaces.clear()
        self._undo.clear()
        self._redo.clear()
        self.surfaces_changed.emit()
        self.set_current(None)

    # --- undo / redo (snapshot based) --------------------------------------
    def _snapshot(self) -> str:
        return json.dumps({"surfaces": [s.to_dict() for s in self._surfaces], "current": self._current})

    def push_undo(self) -> None:
        self._undo.append(self._snapshot())
        del self._undo[:-UNDO_LIMIT]
        self._redo.clear()

    def _restore(self, snap: str) -> None:
        data = json.loads(snap)
        self._surfaces = [Surface.from_dict(d) for d in data["surfaces"]]
        self.surfaces_changed.emit()
        self._current = None
        self.set_current(data.get("current") if self.get(data.get("current")) else None)

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self._restore(self._undo.pop())
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self._restore(self._redo.pop())
        return True

    # --- persistence --------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "test_pattern": self.test_pattern,
            "canvas_size": list(self.canvas_size),
            "surfaces": [s.to_dict() for s in self._surfaces],
        }

    def load_dict(self, data: dict) -> None:
        self.clear()
        self.enabled = bool(data.get("enabled", True))
        self.test_pattern = bool(data.get("test_pattern", False))
        if data.get("canvas_size"):
            self.canvas_size = tuple(int(v) for v in data["canvas_size"])
        self._surfaces = [Surface.from_dict(d) for d in data.get("surfaces", [])]
        self.surfaces_changed.emit()
        self.settings_changed.emit()
