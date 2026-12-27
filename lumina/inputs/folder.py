"""Folder player: plays all videos of a folder (incl. subfolders) in random order, endlessly.

It plugs into the LiveHub like a camera: one player per folder no matter how many clips use it, so every
video is decoded once; each clip runs its own effects and transform on the shared frames.

* A worker thread scans the folder (every RESCAN_S; new files are picked up, deleted ones dropped) and
  pre-loads the next clip: opens the decoder, seeks to the (optional random) entry point and waits for the
  first decoded frame. Opening never happens on the GUI thread.
* The renderer pulls frames (`latest()`, GUI thread, cheap): the player switches to the pre-loaded clip when
  the current one reaches its planned length (rest of the file, or a random "max duration"), or on skip.
  If the next clip is not ready yet, the current one simply keeps playing (it loops) - never a black frame.
* The cross-fade runs on the GPU: during a fade the published frame carries `mix_from` (outgoing frame)
  and `mix` (weight of the incoming one), see RenderEngine._process_source.
* Sound is never decoded (always muted).
* Broken files (cannot be opened, decoder error, no frame within OPEN_TIMEOUT_S) are logged and skipped
  until the file changes (mtime / size). Nothing here may raise into the renderer.

device string: the folder path. Settings come from MediaItem.options (see DEFAULTS).
"""

from __future__ import annotations

import collections
import dataclasses
import logging
import os
import random
import threading
import time

from PySide6.QtCore import QObject, Signal

from lumina.inputs.live import HUB, SharedCapture
from lumina.media.probe import VIDEO_EXTENSIONS
from lumina.playback.frames import FrameData

log = logging.getLogger(__name__)

FOLDER = "folder"
DISPLAY_NAME = "Folder Player…"

DEFAULTS = {
    "crossfade": 1.0,        # seconds, 0..3
    "random_start": False,   # long clips start at a random point
    "max_enabled": False,    # limit the play time per clip ...
    "max_min": 20.0,         # ... to a random value between max_min and max_max seconds
    "max_max": 60.0,
    "paused": False,
}
MAX_CROSSFADE = 3.0

RESCAN_S = 5.0
LINGER_S = 20.0               # keep playing this long after the last clip lets go (column switches)
OPEN_TIMEOUT_S = 5.0          # pre-loaded clip must deliver its first frame within this time
STALL_S = 4.0                 # playing clip delivers no new frame for this long -> skip it
FALLBACK_LENGTH_S = 60.0      # play length of files without a known duration
RANDOM_START_MIN_S = 20.0     # without max duration: random entry only for clips longer than this


def normalize_options(options: dict | None) -> dict:
    o = dict(DEFAULTS)
    for k, v in (options or {}).items():
        if k in DEFAULTS:
            o[k] = v
    try:
        o["crossfade"] = max(0.0, min(MAX_CROSSFADE, float(o["crossfade"])))
        lo = max(1.0, float(o["max_min"]))
        hi = max(lo, float(o["max_max"]))
        o["max_min"], o["max_max"] = lo, hi
    except (TypeError, ValueError):
        o.update({k: DEFAULTS[k] for k in ("crossfade", "max_min", "max_max")})
    for k in ("random_start", "max_enabled", "paused"):
        o[k] = bool(o[k])
    return o


def is_video_file(name: str) -> bool:
    return not name.startswith(".") and os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS


def scan_folder(root: str) -> dict[str, tuple[float, int]]:
    """All video files below root -> (mtime, size). Unreadable entries are ignored."""
    found: dict[str, tuple[float, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda _e: None):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            if not is_video_file(name):
                continue
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size > 0:
                found[full] = (st.st_mtime, st.st_size)
    return found


class FolderEvents(QObject):
    """Status changes of folder players (emitted from any thread, delivered queued to the UI)."""
    changed = Signal(str)        # capture key


EVENTS = FolderEvents()


@dataclasses.dataclass
class _Clip:
    path: str
    src: object                  # VideoFileSource
    entry: float                 # start position inside the file
    length: float                # planned play time from entry

    def elapsed(self) -> float:
        return self.src.timeline_position() - self.entry


class FolderCapture(SharedCapture):
    def __init__(self, key: str, device: str):
        super().__init__(key)
        self.root = device
        self._opts = dict(DEFAULTS)
        self._state = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._rng = random.Random()

        self._files: dict[str, tuple[float, int]] = {}     # playable candidates (path -> mtime, size)
        self._unsettled: dict[str, tuple[float, int]] = {} # new files seen once (may still be copying)
        self._scanned = False
        self._bad: dict[str, tuple[float, int] | None] = {}
        self.bad_log: collections.deque[tuple[str, str]] = collections.deque(maxlen=100)
        self._bag: list[str] = []
        self._last_pick: str | None = None

        self._cur: _Clip | None = None
        self._old: _Clip | None = None       # outgoing clip while a cross-fade runs
        self._fade = 0.0
        self._next: _Clip | None = None
        self._retire: list[object] = []
        self._skip = False
        self._out: FrameData | None = None
        self._tick = 0.0
        self._last_serial = -1
        self._last_change = 0.0
        self._advance_failed = False
        self.current_path = ""
        self.clips_played = 0

    # --- settings / commands (GUI thread) --------------------------------------
    @property
    def options(self) -> dict:
        return dict(self._opts)

    def configure(self, options: dict | None) -> None:
        new = normalize_options(options)
        with self._state:
            was_paused = self._opts["paused"]
            self._opts = new
            if new["paused"] != was_paused:
                for clip in (self._cur, self._old):
                    if clip is not None:
                        clip.src.pause() if new["paused"] else clip.src.play()
        if new["paused"] != was_paused:
            EVENTS.changed.emit(self.key)

    def skip(self) -> None:
        with self._state:
            self._skip = True
        self._wake.set()

    @property
    def paused(self) -> bool:
        return self._opts["paused"]

    @property
    def file_count(self) -> int:
        return len(self._files)

    @property
    def bad_count(self) -> int:
        return sum(1 for p in self._bad if self._is_bad(p))

    def status_text(self) -> str:
        if not os.path.isdir(self.root):
            return "folder not found"
        if not self._scanned:
            return "scanning…"
        n = len(self._files)
        text = f"{n} video{'s' if n != 1 else ''}"
        bad = self.bad_count
        if bad:
            text += f" · {bad} skipped (broken)"
        if self._opts["paused"]:
            text += " · paused"
        if self.current_path:
            text += f" · {os.path.basename(self.current_path)}"
        elif n - bad <= 0:
            text += " · nothing to play"
        return text

    def status_short(self) -> str:
        if not os.path.isdir(self.root):
            return "folder not found"
        if not self._scanned:
            return "scanning…"
        n = len(self._files) - self.bad_count
        return f"{n} clip{'s' if n != 1 else ''}" + (" · paused" if self._opts["paused"] else "")

    # --- lifecycle --------------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._worker, name=f"folder:{self.root[-40:]}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(OPEN_TIMEOUT_S + 3.0)
            self._thread = None
        with self._state:
            sources = [c.src for c in (self._cur, self._old, self._next) if c is not None] + self._retire
            self._cur = self._old = self._next = None
            self._retire = []
        for src in sources:
            self._close_source(src)

    # --- frames (GUI thread, called by every view each render tick) -------------
    def latest(self) -> FrameData | None:
        now = time.perf_counter()
        if now - self._tick < 0.003:          # several clips share this player: advance once per tick
            return self._out
        self._tick = now
        try:
            self._advance(now)
            self._advance_failed = False
        except Exception:  # noqa: BLE001  (never break the render loop)
            if not self._advance_failed:
                log.exception("Folder player %s failed to advance", self.root)
            self._advance_failed = True
        return self._out

    def _advance(self, now: float) -> None:
        with self._state:
            paused = self._opts["paused"]
            if self._cur is None:
                if self._next is None:
                    return
                self._switch(0.0)
            cur = self._cur
            if cur.src.error:
                self._mark_bad(cur.path, f"decoder error: {cur.src.error}")
                self._skip = True
            frame = cur.src.current_frame()
            if frame is not None and frame.serial != self._last_serial:
                self._last_serial, self._last_change = frame.serial, now
            elif not paused and self._old is None and now - self._last_change > STALL_S and not self._skip:
                log.warning("Folder player: %s delivers no frames, skipping", os.path.basename(cur.path))
                self._skip = True
            if self._next is not None:
                fade = 0.0 if paused else self._fade_for(cur, self._next)
                if self._skip or (not paused and cur.elapsed() >= cur.length - fade):
                    self._switch(fade)
                    cur = self._cur
                    frame = cur.src.current_frame()
            out = frame
            if self._old is not None:
                m = cur.elapsed() / self._fade if self._fade > 0 else 1.0
                if m >= 1.0:
                    self._retire_clip(self._old)
                    self._old = None
                else:
                    old_frame = self._old.src.current_frame()
                    if frame is None:
                        out = old_frame
                    elif old_frame is not None:
                        out = dataclasses.replace(frame, mix_from=old_frame, mix=max(0.0, m))
            if out is not None:
                self._out = out
                self.width, self.height = out.width, out.height
                if out.serial != getattr(self, "_pub_serial", None):
                    self._pub_serial = out.serial
                    self.frames_received += 1

    def _fade_for(self, cur: _Clip, nxt: _Clip) -> float:
        f = self._opts["crossfade"]
        return max(0.0, min(f, cur.length * 0.5, nxt.length * 0.5))

    def _switch(self, fade: float) -> None:
        """Make the pre-loaded clip current (state lock held)."""
        nxt, self._next = self._next, None
        if self._old is not None:          # a fade is still running: end it now
            self._retire_clip(self._old)
            self._old = None
        if not self._opts["paused"]:
            nxt.src.play()
        if self._cur is not None:
            if fade > 0.01 and self._out is not None:
                self._old, self._fade = self._cur, fade
            else:
                self._retire_clip(self._cur)
        self._cur = nxt
        self._skip = False
        self._last_change = time.perf_counter()
        self.current_path = nxt.path
        self.clips_played += 1
        log.info("Folder player: %s (from %.1f s, %.1f s)", os.path.basename(nxt.path), nxt.entry, nxt.length)
        self._wake.set()
        EVENTS.changed.emit(self.key)

    def _retire_clip(self, clip: _Clip) -> None:
        self._retire.append(clip.src)
        self._wake.set()

    # --- worker thread -------------------------------------------------------------
    def _worker(self) -> None:
        next_scan = 0.0
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                if now >= next_scan:
                    self._scan()
                    next_scan = now + RESCAN_S
                self._close_retired()
                with self._state:
                    need = self._next is None
                if need:
                    self._preload()
            except Exception:  # noqa: BLE001
                log.exception("Folder player %s: worker error", self.root)
            self._wake.wait(0.25)
            self._wake.clear()
        self._close_retired()

    def _close_retired(self) -> None:
        with self._state:
            sources, self._retire = self._retire, []
        for src in sources:
            self._close_source(src)

    @staticmethod
    def _close_source(src) -> None:
        try:
            src.close()
        except Exception:  # noqa: BLE001
            log.debug("closing decoder failed", exc_info=True)

    def _scan(self) -> None:
        if not os.path.isdir(self.root):
            changed = bool(self._files) or self.error != "folder not found"
            with self._state:
                self._files, self._bag = {}, []
            self.error = "folder not found"
            self._scanned = True
            if changed:
                log.warning("Folder player: folder not found: %s", self.root)
                EVENTS.changed.emit(self.key)
            return
        found = scan_folder(self.root)
        with self._state:
            old = self._files
            if not self._scanned:
                files = found
            else:
                # files that appeared after the first scan are taken once they stopped changing
                files, unsettled = {}, {}
                for path, st in found.items():
                    if path in old or self._unsettled.get(path) == st:
                        files[path] = st
                    else:
                        unsettled[path] = st
                self._unsettled = unsettled
            added = [p for p in files if p not in old]
            removed = [p for p in old if p not in files]
            self._files = files
            if removed:
                self._bag = [p for p in self._bag if p in files]
            for p in added if self._scanned else ():
                self._bag.insert(self._rng.randint(0, len(self._bag)), p)
            first = not self._scanned
            self._scanned = True
        if added and not first:
            log.info("Folder player %s: %d new file(s)", self.root, len(added))
        if added or removed or first:
            self._update_error()
            EVENTS.changed.emit(self.key)

    def _update_error(self) -> None:
        if not os.path.isdir(self.root):
            self.error = "folder not found"
            return
        playable = any(not self._is_bad(p) for p in self._files)
        self.error = None if playable or self._cur is not None else "no playable videos in folder"

    def _is_bad(self, path: str) -> bool:
        return path in self._bad and self._bad[path] == self._files.get(path, self._bad[path])

    def _mark_bad(self, path: str, reason: str) -> None:
        if self._is_bad(path):
            return
        self._bad[path] = self._files.get(path)
        self.bad_log.append((path, reason))
        log.warning("Folder player: skipping %s: %s", path, reason)
        self._update_error()
        EVENTS.changed.emit(self.key)

    def _pick(self) -> str | None:
        with self._state:
            candidates = [p for p in self._files if not self._is_bad(p)]
            if not candidates:
                return None
            while True:
                if not self._bag:
                    self._bag = candidates[:]
                    self._rng.shuffle(self._bag)
                    # the bag is consumed from the end: never the same clip twice in a row
                    if len(self._bag) > 1 and self._bag[-1] == self._last_pick:
                        self._bag[0], self._bag[-1] = self._bag[-1], self._bag[0]
                path = self._bag.pop()
                if path in self._files and not self._is_bad(path):
                    if path == self._last_pick and len(candidates) > 1 and self._bag:
                        self._bag.insert(0, path)
                        continue
                    self._last_pick = path
                    return path

    def _plan(self, duration: float) -> tuple[float, float]:
        """(entry, length) for a clip of the given duration (0 = unknown)."""
        o = self._opts
        limit = self._rng.uniform(o["max_min"], o["max_max"]) if o["max_enabled"] else None
        entry = 0.0
        if duration <= 0:
            return 0.0, limit or FALLBACK_LENGTH_S
        if o["random_start"]:
            if limit is not None and duration > limit + 1.0:
                entry = self._rng.uniform(0.0, duration - limit)
            elif limit is None and duration > RANDOM_START_MIN_S:
                entry = self._rng.uniform(0.0, duration * 0.75)
        rest = duration - entry
        length = min(limit, rest) if limit is not None else rest
        return entry, max(0.3, length)

    def _preload(self) -> None:
        path = self._pick()
        if path is None:
            self._update_error()
            return
        from lumina.playback.video_source import VideoFileSource
        try:
            src = VideoFileSource(path, loop=True, with_audio=False)
        except Exception as exc:  # noqa: BLE001
            self._mark_bad(path, f"cannot open: {exc}")
            return
        try:
            entry, length = self._plan(src.duration)
            if entry > 0:
                src.seek(entry)
            deadline = time.monotonic() + OPEN_TIMEOUT_S
            frame = None
            while frame is None:
                if self._stop.is_set():
                    self._close_source(src)
                    return
                if src.error:
                    raise RuntimeError(src.error)
                if time.monotonic() > deadline:
                    raise RuntimeError(f"no video frame within {OPEN_TIMEOUT_S:.0f} s")
                frame = src.current_frame()
                if frame is None:
                    time.sleep(0.01)
        except Exception as exc:  # noqa: BLE001
            self._close_source(src)
            self._mark_bad(path, str(exc))
            return
        with self._state:
            if self._stop.is_set():
                stale = True
            else:
                stale = False
                self._next = _Clip(path, src, entry, length)
        if stale:
            self._close_source(src)
        else:
            self.error = None


HUB.register_kind(FOLDER, FolderCapture, linger_s=LINGER_S)
