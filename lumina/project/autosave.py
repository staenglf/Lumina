"""Last-state autosave: Lumina reopens exactly where it was after a restart, crash or power cut.

The complete show (same format as a project, media paths absolute) is written to
%APPDATA%/Lumina/last_state.lumina a few seconds after every change, at least every PERIODIC_S
(launched clips, crossfader, ...) and on exit. The file carries the original project path and whether
the show had unsaved changes, so after a restore "Save" still goes to the right project and nothing
looks saved that was not. Writes are atomic (temp file + replace): a crash during a write keeps the
previous state.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from lumina.core.paths import user_data_dir
from lumina.project.io import ProjectError, load_project, session_to_dict

log = logging.getLogger(__name__)

STATE_FILE = "last_state.lumina"
DEBOUNCE_MS = 3000        # write this long after the last change
PERIODIC_S = 30.0         # ... and at least this often while something may have changed


def state_path() -> Path:
    return user_data_dir() / STATE_FILE


def write_state(session, path: Path | None = None, clean_exit: bool = False) -> Path:
    path = Path(path or state_path())
    data = session_to_dict(session, None)
    data["autosave"] = {"project_path": session.path or "", "modified": bool(session.modified),
                        "saved_at": time.time(), "clean_exit": clean_exit}
    fd, tmp = tempfile.mkstemp(prefix=".last_state-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def read_meta(path: Path | None = None) -> dict | None:
    path = Path(path or state_path())
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("autosave") or {}
    except (OSError, ValueError):
        return None


def restore_state(session, path: Path | None = None) -> tuple[list[str], dict]:
    """Load the last state into the session. Returns (warnings, meta). Raises ProjectError."""
    path = Path(path or state_path())
    if not path.exists():
        raise ProjectError("no saved state")
    meta = read_meta(path) or {}
    warnings = load_project(session, path)
    project = meta.get("project_path") or None
    session.set_path(project if project and os.path.exists(project) else None)
    session.set_modified(bool(meta.get("modified", True)) or not session.path)
    return warnings, meta


class AutosaveManager(QObject):
    def __init__(self, session, path: Path | None = None, parent=None):
        super().__init__(parent)
        self.session = session
        self.path = Path(path or state_path())
        self.writes = 0
        self.last_error = ""
        self._pending = True
        self._last_write = 0.0
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(DEBOUNCE_MS)
        self._debounce.timeout.connect(self.save_now)
        self._periodic = QTimer(self)
        self._periodic.setInterval(int(PERIODIC_S * 1000))
        self._periodic.timeout.connect(self.save_now)
        session.content_changed.connect(self._changed)
        session.path_changed.connect(self._changed)
        session.layers.column_launched.connect(self._changed)
        session.crossfader.changed.connect(self._changed)
        self._periodic.start()

    def _changed(self, *_):
        self._pending = True
        if not self._debounce.isActive():
            self._debounce.start()

    def save_now(self, clean_exit: bool = False) -> bool:
        try:
            write_state(self.session, self.path, clean_exit)
        except Exception as exc:  # noqa: BLE001  (disk full, permissions: never disturb the show)
            if str(exc) != self.last_error:
                log.warning("Autosave failed: %s", exc)
            self.last_error = str(exc)
            return False
        self.last_error = ""
        self._pending = False
        self._last_write = time.time()
        self.writes += 1
        return True

    def stop(self, final_save: bool = True) -> None:
        self._debounce.stop()
        self._periodic.stop()
        if final_save:
            self.save_now(clean_exit=True)
