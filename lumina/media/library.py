"""MediaLibrary: the ordered collection of imported media."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from lumina.media.item import LIVE_KINDS, MediaItem
from lumina.media.probe import probe, is_supported

log = logging.getLogger(__name__)


class MediaLibrary(QObject):
    item_added = Signal(str)
    item_removed = Signal(str)
    item_updated = Signal(str)
    options_changed = Signal(str)           # media uid (MediaItem.options changed; also emits item_updated)
    action_requested = Signal(str, str)     # media uid, action (e.g. "skip" for a folder player)
    cleared = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: dict[str, MediaItem] = {}

    # --- queries -------------------------------------------------------
    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(list(self._items.values()))

    def get(self, uid: str | None) -> MediaItem | None:
        return self._items.get(uid) if uid else None

    def ids(self) -> list[str]:
        return list(self._items)

    def find_by_path(self, path: str) -> MediaItem | None:
        target = str(Path(path).resolve()).lower()
        for item in self._items.values():
            if item.path.lower() == target:
                return item
        return None

    # --- mutation ------------------------------------------------------
    def import_files(self, paths, allow_duplicates: bool = False) -> list[MediaItem]:
        """Probe and add files. Returns the added (or already existing) items."""
        result = []
        for p in paths:
            p = str(p)
            if not is_supported(p):
                log.info("Skipping unsupported file %s", p)
                continue
            existing = None if allow_duplicates else self.find_by_path(p)
            if existing:
                result.append(existing)
                continue
            item = probe(p)
            if item.error and not item.missing:
                log.warning("Import failed for %s: %s", p, item.error)
            self.add_item(item)
            result.append(item)
        return result

    def find_live(self, kind: str, device: str) -> MediaItem | None:
        return next((i for i in self._items.values() if i.kind == kind and i.device == device), None)

    def add_live(self, kind: str, device: str, name: str) -> MediaItem:
        """Add a camera / NDI input (or return the existing item for that device)."""
        existing = self.find_live(kind, device)
        if existing:
            return existing
        item = MediaItem(path=f"{kind}:{device}", name=name, kind=kind, device=device)
        self.add_item(item)
        return item

    def set_options(self, uid: str, **options) -> None:
        """Change per-input settings (MediaItem.options); engines observe item_updated."""
        item = self._items.get(uid)
        if item is None:
            return
        merged = {**item.options, **options}
        if merged != item.options:
            item.options = merged
            self.options_changed.emit(uid)
            self.item_updated.emit(uid)

    def request_action(self, uid: str, action: str) -> None:
        """One-shot command for a running input (e.g. "skip"); no state change."""
        if uid in self._items:
            self.action_requested.emit(uid, action)

    def update_item(self, uid: str, **kwargs) -> None:
        item = self._items.get(uid)
        if item is None:
            return
        for k, v in kwargs.items():
            setattr(item, k, v)
        self.item_updated.emit(uid)

    def add_item(self, item: MediaItem) -> None:
        self._items[item.uid] = item
        self.item_added.emit(item.uid)

    def remove(self, uid: str) -> None:
        if self._items.pop(uid, None) is not None:
            self.item_removed.emit(uid)

    def clear(self) -> None:
        self._items.clear()
        self.cleared.emit()

    # --- persistence ---------------------------------------------------
    def to_list(self, base_dir: Path | None = None) -> list[dict]:
        out = []
        for item in self._items.values():
            if item.is_live:
                d = {"uid": item.uid, "path": item.path, "name": item.name, "kind": item.kind,
                     "device": item.device}
                if item.options:
                    d["options"] = dict(item.options)
                out.append(d)
                continue
            d = {"uid": item.uid, "path": item.path, "name": item.name}
            if base_dir is not None:
                try:
                    d["relpath"] = str(Path(item.path).relative_to(base_dir))
                except ValueError:
                    pass
            out.append(d)
        return out

    def load_list(self, entries: list[dict], base_dir: Path | None = None) -> list[str]:
        """Re-probe stored media. Relative paths (next to the project) win over absolute ones."""
        warnings = []
        for entry in entries:
            if entry.get("kind") in LIVE_KINDS:
                self.add_item(MediaItem(path=entry.get("path", ""), name=entry.get("name", "Live"),
                                        kind=entry["kind"], device=entry.get("device", ""),
                                        options=dict(entry.get("options") or {}),
                                        uid=entry.get("uid") or MediaItem.__dataclass_fields__["uid"].default_factory()))
                continue
            candidates = []
            if base_dir is not None and entry.get("relpath"):
                candidates.append(base_dir / entry["relpath"])
            candidates.append(Path(entry["path"]))
            path = next((c for c in candidates if c.exists()), candidates[-1])
            item = probe(path)
            item.uid = entry.get("uid") or item.uid
            item.name = entry.get("name") or item.name
            if item.missing:
                warnings.append(f"Missing media: {entry['path']}")
            self.add_item(item)
        return warnings
