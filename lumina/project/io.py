"""Project file format (*.lumina, JSON).

Layout (version 2):
{
  "format": "lumina-project", "version": 2, "app_version": "...",
  "composition": {"width": 1920, "height": 1080},
  "media":   [{"uid", "path", "relpath", "name", "kind", "device"}],   # files, cameras, NDI sources
  "layers":  [Layer.to_dict(), ...]            # bottom -> top, each with its clips {column: Clip}
  "deck":    {"columns": [...], "active_column", "transition", ...},
  "crossfader": Crossfader.to_dict(),
  "clock":   {"bpm", "beats_per_bar"},
  "master_effects": [effect dicts]           # composition effects (after the layer mix)
  "mapping": MappingModel.to_dict(),
  "output":  OutputConfig.to_dict(),
  "presets": {name: [effect dicts]},
  ...      further optional sections registered in EXTRA_SECTIONS (modulation, control, ndi, ...)
}

Version history
  1  Lumina 0.1: a layer = one medium + effects
  2  clip grid: layers hold clips (source, effects, transform, playback) per column;
     v1 layers are migrated into a clip in column 1 (see Layer.from_dict).

Media paths are stored absolute and relative to the project file; on load the
relative path wins so a project folder can be moved or copied to another PC.
Newer sections can be added freely; `migrate()` upgrades older versions.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from lumina import __version__
from lumina.session import Session

PROJECT_EXT = ".lumina"
FORMAT_ID = "lumina-project"
FORMAT_VERSION = 2

# Optional sections: name -> (getter(session) -> dict, loader(session, dict)). Modules register here so
# the project format grows without this file knowing every subsystem.
EXTRA_SECTIONS: dict = {}


def register_section(name: str, getter, loader) -> None:
    EXTRA_SECTIONS[name] = (getter, loader)


class ProjectError(Exception):
    pass


def session_to_dict(session: Session, project_path: Path | None = None) -> dict:
    base = project_path.parent if project_path else None
    w, h = session.composition_size
    return {
        "format": FORMAT_ID,
        "version": FORMAT_VERSION,
        "app_version": __version__,
        "composition": {"width": w, "height": h},
        "media": session.media.to_list(base),
        "layers": session.layers.to_list(),
        "current_layer": session.layers.current.uid if session.layers.current else None,
        "deck": session.layers.deck_dict(),
        "crossfader": session.crossfader.to_dict(),
        "clock": session.clock.to_dict(),
        "modulation": session.modulation.to_list(),
        "ndi": {"outputs": session.ndi.to_list()},
        "audio_analysis": session.audio_settings.to_dict(),
        "control": session.control.to_dict(),
        "recording": session.recording.to_dict(),
        "safety": {"strobe_limit_hz": session.strobe_limit_hz, "flash_guard": session.flash_guard},
        "master_effects": session.master_fx.to_list(),
        "mapping": session.mapping.to_dict(),
        "output": session.output.to_dict(),
        "presets": session.presets.to_dict(),
        **{name: getter(session) for name, (getter, _) in EXTRA_SECTIONS.items()},
    }


def save_project(session: Session, path: str | Path) -> None:
    path = Path(path)
    if path.suffix.lower() != PROJECT_EXT:
        path = path.with_suffix(PROJECT_EXT)
    data = session_to_dict(session, path)
    # atomic write: never leave a half-written project behind
    fd, tmp = tempfile.mkstemp(prefix=".lumina-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    session.set_path(str(path))
    session.set_modified(False)


def migrate(data: dict) -> dict:
    version = data.get("version", 0)
    if version > FORMAT_VERSION:
        raise ProjectError(f"Project was saved with a newer Lumina (format v{version})")
    if version < 2:
        data = _migrate_v1_to_v2(data)
    return data


def _migrate_v1_to_v2(data: dict) -> dict:
    """v1 layers become one clip each (done by Layer.from_dict). Layers that only fed a mapping
    surface (hidden) used to be stretched onto the surface as a whole; in v2 a surface shows the
    layer canvas (composition sized), so their clip is set to Stretch to keep the same picture."""
    surface_layers = {s.get("source") for s in data.get("mapping", {}).get("surfaces", [])}
    for layer in data.get("layers", []):
        if layer.get("uid") in surface_layers and not layer.get("visible", True):
            layer["fit_mode"] = "stretch"
    data["version"] = 2
    return data


def load_project(session: Session, path: str | Path, restore_output: bool = True) -> list[str]:
    """Replace the session content with the project. Returns warnings (e.g. missing media)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectError(f"Cannot read project: {exc}") from exc
    if data.get("format") != FORMAT_ID:
        raise ProjectError("Not a Lumina project file")
    data = migrate(data)

    session.clear()
    session.begin_load()
    try:
        comp = data.get("composition", {})
        session.set_composition_size(comp.get("width", 1920), comp.get("height", 1080))
        warnings = session.media.load_list(data.get("media", []), path.parent)
        session.presets.merge(data.get("presets", {}))
        session.layers.load_list(data.get("layers", []))
        session.layers.load_deck(data.get("deck", {}))
        if data.get("current_layer"):
            session.layers.set_current(data["current_layer"])
        session.crossfader.load_dict(data.get("crossfader", {}))
        session.clock.load_dict(data.get("clock", {}))
        session.modulation.load_list(data.get("modulation", []))
        session.ndi.load_list(data.get("ndi", {}).get("outputs", []))
        session.audio_settings.load_dict(data.get("audio_analysis"))
        session.control.load_dict(data.get("control"))
        session.recording.load_dict(data.get("recording"))
        session.strobe_limit_hz = float(data.get("safety", {}).get("strobe_limit_hz", 3.0))
        session.flash_guard = bool(data.get("safety", {}).get("flash_guard", True))
        session.master_fx.load_list(data.get("master_effects"))
        session.mapping.load_dict(data.get("mapping", {}))
        if restore_output:
            session.output.load_dict(data.get("output", {}))
        for name, (_, loader) in EXTRA_SECTIONS.items():
            try:
                loader(session, data.get(name) or {})
            except Exception as exc:  # noqa: BLE001 - a broken optional section must not block loading
                warnings.append(f"Could not restore {name}: {exc}")
        session.set_path(str(path))
    finally:
        session.end_load()
    return warnings
