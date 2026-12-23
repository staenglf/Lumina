"""Effect presets: named effect chains that can be applied to any layer.

Presets live in the user preset folder (one .lmfx JSON file per preset) so they
are available in every project, and are additionally embedded in project files.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from lumina.core.paths import presets_dir
from lumina.effects.base import EffectInstance

log = logging.getLogger(__name__)

PRESET_EXT = ".lmfx"
PRESET_FORMAT = "lumina-effect-preset"


def _safe_filename(name: str) -> str:
    return re.sub(r"[^\w\- ]+", "_", name).strip() or "preset"


class PresetLibrary(QObject):
    changed = Signal()

    def __init__(self, directory: Path | None = None, parent=None):
        super().__init__(parent)
        self._dir = directory
        self._presets: dict[str, list[dict]] = {}

    @property
    def directory(self) -> Path:
        return self._dir or presets_dir()

    def names(self) -> list[str]:
        return sorted(self._presets, key=str.lower)

    def get(self, name: str) -> list[dict] | None:
        return self._presets.get(name)

    def instances(self, name: str) -> list[EffectInstance]:
        return [EffectInstance.from_dict(d, keep_uid=False) for d in self._presets.get(name, [])]

    def save(self, name: str, effects: list[EffectInstance], persist: bool = True) -> None:
        self._presets[name] = [e.to_dict() for e in effects]
        if persist:
            self._write(name)
        self.changed.emit()

    def delete(self, name: str) -> None:
        if self._presets.pop(name, None) is not None:
            path = self.directory / f"{_safe_filename(name)}{PRESET_EXT}"
            path.unlink(missing_ok=True)
            self.changed.emit()

    # --- files ---------------------------------------------------------
    def _write(self, name: str) -> None:
        self.export(name, self.directory / f"{_safe_filename(name)}{PRESET_EXT}")

    def export(self, name: str, path: str | Path) -> None:
        data = {"format": PRESET_FORMAT, "version": 1, "name": name, "effects": self._presets[name]}
        Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")

    def import_file(self, path: str | Path, persist: bool = True) -> str:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("format") != PRESET_FORMAT:
            raise ValueError("Not a Lumina effect preset")
        name = data.get("name") or Path(path).stem
        self._presets[name] = list(data.get("effects", []))
        if persist:
            self._write(name)
        self.changed.emit()
        return name

    def load_factory_presets(self) -> None:
        """Presets shipped with Lumina (see factory_presets.py); user presets loaded later win."""
        from lumina.effects.factory_presets import FACTORY_PRESETS
        for name, effects in FACTORY_PRESETS.items():
            self._presets.setdefault(name, [dict(e, values=dict(e["values"])) for e in effects])
        self.changed.emit()

    def load_user_presets(self) -> None:
        self.load_factory_presets()
        for path in sorted(self.directory.glob(f"*{PRESET_EXT}")):
            try:
                self.import_file(path, persist=False)
            except Exception as exc:  # noqa: BLE001
                log.warning("Could not load preset %s: %s", path, exc)

    # --- project embedding ----------------------------------------------
    def to_dict(self) -> dict:
        return dict(self._presets)

    def merge(self, presets: dict) -> None:
        for name, effects in presets.items():
            if name not in self._presets:
                self._presets[name] = effects
                self._write(name)
        self.changed.emit()
