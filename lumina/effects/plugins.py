"""Effect plugin loader.

Any `*.py` file in a plugin folder (see core/paths.plugin_dirs) is executed at
startup. A plugin registers effects via `lumina.effects.base.register_effect`.
See plugins/example_wave.py for a template.
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

log = logging.getLogger(__name__)


def load_plugins(directories: list[Path]) -> list[str]:
    loaded = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            name = f"lumina_plugin_{path.stem}"
            try:
                spec = importlib.util.spec_from_file_location(name, path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                loaded.append(str(path))
                log.info("Loaded plugin %s", path)
            except Exception:  # noqa: BLE001 - a broken plugin must not crash the app
                log.exception("Failed to load plugin %s", path)
    return loaded
