"""LayerStack: the deck — ordered layers (index 0 = bottom) and the clip-grid columns.

Columns are global: column *n* is the vertical set of clips at index n of
every layer. Launching a column triggers all of its clips at once (layers
without a clip in that column are cleared, as in Resolume). The stack also
tracks the selected layer (`current`) and the selected clip cell, and holds the
default transition used by layers whose transition is "Global".
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal

from lumina.clips.clip import Clip
from lumina.core.enums import TRANSITIONS
from lumina.layers.layer import Layer

DEFAULT_COLUMNS = 6


class LayerStack(QObject):
    layer_added = Signal(object)        # Layer
    layer_removed = Signal(str)         # uid
    order_changed = Signal()
    current_changed = Signal(object)    # Layer | None
    columns_changed = Signal()          # added / removed / renamed
    selection_changed = Signal()        # selected clip cell changed
    grid_changed = Signal()             # any clip added/removed/moved/activated
    column_launched = Signal(int)
    settings_changed = Signal()         # default transition

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layers: list[Layer] = []
        self._current: str | None = None
        self.columns: list[str] = [f"Column {i + 1}" for i in range(DEFAULT_COLUMNS)]
        self.selected_column: int | None = None
        self.active_column: int | None = None   # last launched column (UI highlight)
        self.transition = "Crossfade"
        self.transition_duration = 0.0

    def __iter__(self):
        return iter(list(self._layers))

    def __len__(self) -> int:
        return len(self._layers)

    @property
    def layers(self) -> list[Layer]:
        """Bottom-to-top render order."""
        return list(self._layers)

    def get(self, uid: str | None) -> Layer | None:
        return next((l for l in self._layers if l.uid == uid), None) if uid else None

    def index_of(self, uid: str) -> int:
        return next((i for i, l in enumerate(self._layers) if l.uid == uid), -1)

    def next_name(self) -> str:
        names = {l.name for l in self._layers}
        n = len(self._layers) + 1
        while f"Layer {n}" in names:
            n += 1
        return f"Layer {n}"

    def add_layer(self, media_id: str | None = None, name: str | None = None, index: int | None = None) -> Layer:
        layer = Layer(name or self.next_name())
        if media_id:
            layer.set("media_id", media_id)
        self.insert(layer, index)
        return layer

    def insert(self, layer: Layer, index: int | None = None) -> None:
        layer.setParent(self)
        layer.deck = self
        self._layers.insert(len(self._layers) if index is None else index, layer)
        layer.clips_changed.connect(self._on_clips_changed)
        layer.active_changed.connect(self.grid_changed.emit)
        self._ensure_columns(layer)
        self.layer_added.emit(layer)
        self.order_changed.emit()
        if self._current is None:
            self.set_current(layer.uid)

    def remove(self, uid: str) -> None:
        idx = self.index_of(uid)
        if idx < 0:
            return
        layer = self._layers.pop(idx)
        self.layer_removed.emit(uid)
        self.order_changed.emit()
        if self._current == uid:
            self.set_current(self._layers[min(idx, len(self._layers) - 1)].uid if self._layers else None)
        layer.deleteLater()

    def move(self, uid: str, new_index: int) -> None:
        idx = self.index_of(uid)
        new_index = max(0, min(len(self._layers) - 1, new_index))
        if idx < 0 or idx == new_index:
            return
        self._layers.insert(new_index, self._layers.pop(idx))
        self.order_changed.emit()

    def clear(self) -> None:
        for layer in list(self._layers):
            self.remove(layer.uid)
        self.columns = [f"Column {i + 1}" for i in range(DEFAULT_COLUMNS)]
        self.selected_column = None
        self.active_column = None
        self.transition, self.transition_duration = "Crossfade", 0.0
        self.columns_changed.emit()
        self.settings_changed.emit()

    def set_transition(self, kind: str | None = None, duration: float | None = None) -> None:
        if kind is not None and kind in TRANSITIONS:
            self.transition = kind
        if duration is not None:
            self.transition_duration = min(max(float(duration), 0.0), 10.0)
        self.settings_changed.emit()

    # --- selection -----------------------------------------------------
    @property
    def current(self) -> Layer | None:
        return self.get(self._current)

    def set_current(self, uid: str | None) -> None:
        if uid != self._current:
            self._current = uid
            self.current_changed.emit(self.get(uid))
            self.selection_changed.emit()

    def select_clip(self, layer_uid: str, column: int | None) -> None:
        changed = column != self.selected_column
        self.selected_column = column
        if layer_uid != self._current:
            self.set_current(layer_uid)   # emits selection_changed
        elif changed:
            self.selection_changed.emit()

    @property
    def selected_clip(self) -> Clip | None:
        """The clip shown in the inspector: selected cell, else the current layer's active clip."""
        layer = self.current
        if layer is None:
            return None
        if self.selected_column is not None and self.selected_column in layer.clips:
            return layer.clips[self.selected_column]
        return layer.active_clip

    def find_clip(self, clip_uid: str) -> tuple[Layer, int] | None:
        for layer in self._layers:
            col = layer.column_of(clip_uid)
            if col is not None:
                return layer, col
        return None

    def all_clips(self):
        for layer in self._layers:
            for col, clip in sorted(layer.clips.items()):
                yield layer, col, clip

    # --- columns -------------------------------------------------------
    def _ensure_columns(self, layer: Layer | None = None) -> None:
        needed = max([len(self.columns)] + [max(l.clips) + 1 for l in self._layers if l.clips])
        if needed > len(self.columns):
            for i in range(len(self.columns), needed):
                self.columns.append(f"Column {i + 1}")
            self.columns_changed.emit()

    def _on_clips_changed(self) -> None:
        self._ensure_columns()
        self.grid_changed.emit()

    def add_column(self, index: int | None = None, name: str | None = None) -> int:
        index = len(self.columns) if index is None else max(0, min(index, len(self.columns)))
        self.columns.insert(index, name or f"Column {len(self.columns) + 1}")
        if index < len(self.columns) - 1:
            for layer in self._layers:
                layer.shift_columns(index, +1)
        self.columns_changed.emit()
        self.grid_changed.emit()
        return index

    def remove_column(self, index: int) -> None:
        if not 0 <= index < len(self.columns) or len(self.columns) <= 1:
            return
        for layer in self._layers:
            if index in layer.clips:
                layer.remove_clip(index)
            layer.shift_columns(index + 1, -1)
        self.columns.pop(index)
        if self.active_column is not None:
            self.active_column = None if self.active_column == index else \
                self.active_column - (1 if self.active_column > index else 0)
        if self.selected_column is not None and self.selected_column >= len(self.columns):
            self.selected_column = None
        self.columns_changed.emit()
        self.grid_changed.emit()

    def rename_column(self, index: int, name: str) -> None:
        if 0 <= index < len(self.columns) and name:
            self.columns[index] = name
            self.columns_changed.emit()

    def duplicate_column(self, index: int) -> int:
        new = self.add_column(index + 1, f"{self.columns[index]} copy")
        for layer in self._layers:
            clip = layer.clip_at(index)
            if clip is not None:
                layer.set_clip(new, clip.copy())
        return new

    def launch_column(self, index: int, now: float | None = None) -> None:
        """Trigger every clip of the column at the same moment (empty cells clear their layer)."""
        if not 0 <= index < len(self.columns):
            return
        now = time.perf_counter() if now is None else now
        self.active_column = index
        for layer in self._layers:
            layer.trigger(index, now=now)
        self.column_launched.emit(index)
        self.grid_changed.emit()

    def clear_all(self) -> None:
        self.active_column = None
        for layer in self._layers:
            layer.clear()
        self.grid_changed.emit()

    # --- clip operations (grid editing) ------------------------------------
    def move_clip(self, src_layer: str, src_col: int, dst_layer: str, dst_col: int, copy: bool = False) -> Clip | None:
        a, b = self.get(src_layer), self.get(dst_layer)
        if a is None or b is None or (a is b and src_col == dst_col):
            return None
        clip = a.clip_at(src_col)
        if clip is None:
            return None
        if copy:
            new = clip.copy()
        else:
            new = a.take_clip(src_col)
        b.set_clip(dst_col, new)
        return new

    def duplicate_clip(self, layer_uid: str, column: int) -> int | None:
        layer = self.get(layer_uid)
        clip = layer.clip_at(column) if layer else None
        if clip is None:
            return None
        target = layer.first_free_column(column + 1)
        layer.set_clip(target, clip.copy())
        return target

    # --- persistence ---------------------------------------------------
    def to_list(self) -> list[dict]:
        return [l.to_dict() for l in self._layers]

    def load_list(self, entries: list[dict]) -> None:
        for entry in entries:
            self.insert(Layer.from_dict(entry))

    def deck_dict(self) -> dict:
        return {"columns": list(self.columns), "active_column": self.active_column,
                "selected_column": self.selected_column, "transition": self.transition,
                "transition_duration": self.transition_duration}

    def load_deck(self, data: dict) -> None:
        cols = data.get("columns")
        if cols:
            self.columns = [str(c) for c in cols]
        self._ensure_columns()
        ac = data.get("active_column")
        self.active_column = int(ac) if ac is not None and int(ac) < len(self.columns) else None
        sc = data.get("selected_column")
        self.selected_column = int(sc) if sc is not None else None
        self.set_transition(data.get("transition", "Crossfade"), data.get("transition_duration", 0.0))
        self.columns_changed.emit()
        self.grid_changed.emit()
