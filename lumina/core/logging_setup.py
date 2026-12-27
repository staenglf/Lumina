"""Application-wide logging to console and a rotating log file.

The GUI thread only puts records into a queue; a background listener thread writes them to the console
and the log file. A slow disk (virus scanner, USB stick, full console buffer) therefore never stalls
rendering – the 4 h soak test measured single log writes blocking the GUI thread for over 120 ms.
"""

import atexit
import logging
import logging.handlers
import queue
import sys

from lumina.core.paths import log_file

_listener: logging.handlers.QueueListener | None = None


def setup_logging(level: int = logging.INFO) -> None:
    global _listener
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)
    stop_logging()
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # windowed PyInstaller builds have no stderr
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(fmt)
        handlers.append(console)
    try:
        fh = logging.handlers.RotatingFileHandler(log_file(), maxBytes=2_000_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        handlers.append(fh)
    except OSError:
        pass
    if not handlers:
        return
    q: queue.SimpleQueue = queue.SimpleQueue()
    root.addHandler(logging.handlers.QueueHandler(q))
    _listener = logging.handlers.QueueListener(q, *handlers, respect_handler_level=True)
    _listener.start()


def stop_logging() -> None:
    """Write out everything still queued and stop the writer thread (also runs at interpreter exit)."""
    global _listener
    if _listener is not None:
        try:
            _listener.stop()
        except Exception:  # noqa: BLE001
            pass
        for h in _listener.handlers:
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        _listener = None


atexit.register(stop_logging)
