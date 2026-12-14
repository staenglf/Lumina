"""Filesystem locations that work both from source and inside a PyInstaller bundle."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from lumina import APP_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Directory of the executable (frozen) or the project root (source)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_dir() -> Path:
    """Directory with bundled read-only resources."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", app_dir()))
    return app_dir()


def user_data_dir() -> Path:
    base = Path(os.environ.get("APPDATA") or Path.home() / ".config")
    path = base / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def presets_dir() -> Path:
    path = user_data_dir() / "presets"
    path.mkdir(parents=True, exist_ok=True)
    return path


def plugin_dirs() -> list[Path]:
    """Folders scanned for effect plugins (user folder first, then next to the app)."""
    user = user_data_dir() / "plugins"
    user.mkdir(parents=True, exist_ok=True)
    dirs = [user, app_dir() / "plugins"]
    if is_frozen():
        dirs.append(resource_dir() / "plugins")
    seen, result = set(), []
    for d in dirs:
        key = str(d.resolve()) if d.exists() else str(d)
        if key not in seen:
            seen.add(key)
            result.append(d)
    return result


def log_file() -> Path:
    return user_data_dir() / "lumina.log"
