"""NDI output: sends rendered frames (composition, output or a layer) as NDI streams.

Configuration lives in the session (`NdiOutputs`, saved with the project). The
`NdiOutputManager` creates one FrameTap (asynchronous GPU readback, BGRA) and
one sender thread per enabled stream, so encoding/sending never blocks the
render loop; if the network is slower than the renderer, old frames are
dropped instead of queueing latency.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
from dataclasses import asdict, dataclass, field

from PySide6.QtCore import QObject, Signal

from lumina.capture.tap import FrameTap
from lumina.core.ids import new_id
from lumina.ndi import lib as ndi

log = logging.getLogger(__name__)


@dataclass
class NdiOutputConfig:
    name: str = "Lumina"
    source: str = "composition"     # composition | output | layer:<uid>
    width: int = 0                  # 0 = source resolution
    height: int = 0
    fps: float = 30.0
    enabled: bool = False
    uid: str = field(default_factory=new_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "NdiOutputConfig":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


class NdiOutputs(QObject):
    """Session model: list of NDI output streams."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.outputs: list[NdiOutputConfig] = []

    def add(self, cfg: NdiOutputConfig | None = None) -> NdiOutputConfig:
        cfg = cfg or NdiOutputConfig(name="Lumina" if not self.outputs else f"Lumina {len(self.outputs) + 1}")
        self.outputs.append(cfg)
        self.changed.emit()
        return cfg

    def remove(self, uid: str) -> None:
        self.outputs = [o for o in self.outputs if o.uid != uid]
        self.changed.emit()

    def get(self, uid: str) -> NdiOutputConfig | None:
        return next((o for o in self.outputs if o.uid == uid), None)

    def update(self, uid: str, **kwargs) -> None:
        cfg = self.get(uid)
        if cfg is None:
            return
        for k, v in kwargs.items():
            setattr(cfg, k, v)
        self.changed.emit()

    def to_list(self) -> list[dict]:
        return [o.to_dict() for o in self.outputs]

    def load_list(self, entries) -> None:
        self.outputs = [NdiOutputConfig.from_dict(d) for d in entries or []]
        self.changed.emit()


class NdiSender:
    """One NDI sender with its own thread."""

    def __init__(self, lib: ndi.NDILib, name: str, fps: float):
        self.lib = lib
        self.name = name
        self.fps = fps
        create = ndi.NDISendCreate(name.encode(), None, False, False)
        self._inst = lib.dll.NDIlib_send_create(ctypes.byref(create))
        if not self._inst:
            raise RuntimeError(f"Could not create NDI sender '{name}' (name in use?)")
        self._queue: queue.Queue = queue.Queue(maxsize=2)
        self._stop = threading.Event()
        self.sent = 0
        self.dropped = 0
        self._thread = threading.Thread(target=self._run, name=f"ndi-send:{name}", daemon=True)
        self._thread.start()

    def push(self, frame, t: float) -> None:
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            self._queue.put_nowait(frame)

    def connections(self) -> int:
        return int(self.lib.dll.NDIlib_send_get_no_connections(self._inst, 0)) if self._inst else 0

    def _run(self) -> None:
        vf = ndi.NDIVideoFrameV2()
        n, d = int(round(self.fps * 1000)), 1000
        while not self._stop.is_set():
            try:
                frame = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            h, w = frame.shape[:2]
            vf.xres, vf.yres = w, h
            vf.FourCC = ndi.FOURCC_BGRA
            vf.frame_rate_N, vf.frame_rate_D = n, d
            vf.picture_aspect_ratio = w / h
            vf.frame_format_type = ndi.FRAME_FORMAT_PROGRESSIVE
            vf.timecode = ndi.TIMECODE_SYNTHESIZE
            vf.p_data = frame.ctypes.data
            vf.line_stride_in_bytes = w * 4
            vf.p_metadata = None
            self.lib.dll.NDIlib_send_send_video_v2(self._inst, ctypes.byref(vf))   # copies synchronously
            self.sent += 1

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2.0)
        if self._inst:
            self.lib.dll.NDIlib_send_destroy(self._inst)
            self._inst = None


class NdiOutputManager(QObject):
    status_changed = Signal()

    def __init__(self, outputs: NdiOutputs, engine, parent=None):
        super().__init__(parent)
        self.outputs = outputs
        self.engine = engine
        self._running: dict[str, tuple[NdiOutputConfig, NdiSender, FrameTap]] = {}
        self.errors: dict[str, str] = {}
        outputs.changed.connect(self.apply)

    def apply(self) -> None:
        wanted = {o.uid: o for o in self.outputs.outputs if o.enabled}
        for uid in list(self._running):
            cfg, sender, tap = self._running[uid]
            new = wanted.get(uid)
            if new is None or (new.name, new.source, new.width, new.height, new.fps) != \
                    (cfg.name, cfg.source, cfg.width, cfg.height, cfg.fps):
                self._stop(uid)
        for uid, cfg in wanted.items():
            if uid in self._running:
                continue
            lib = ndi.NDILib.get()
            if lib is None:
                self.errors[uid] = ndi.NDILib.status()
                continue
            try:
                snapshot = NdiOutputConfig.from_dict(cfg.to_dict())
                sender = NdiSender(lib, cfg.name, cfg.fps)
                tap = FrameTap(cfg.source, sender.push, cfg.width, cfg.height, cfg.fps, bgra=True, opaque=False)
                self.engine.add_tap(tap)
                self._running[uid] = (snapshot, sender, tap)
                self.errors.pop(uid, None)
                log.info("NDI output '%s' started (%s)", cfg.name, cfg.source)
            except Exception as exc:  # noqa: BLE001
                self.errors[uid] = str(exc)
                log.warning("NDI output failed: %s", exc)
        self.status_changed.emit()

    def _stop(self, uid: str) -> None:
        cfg, sender, tap = self._running.pop(uid)
        self.engine.remove_tap(tap)
        sender.close()
        log.info("NDI output '%s' stopped", cfg.name)

    def stats(self, uid: str) -> str:
        if uid in self.errors:
            return self.errors[uid]
        entry = self._running.get(uid)
        if entry is None:
            return "off"
        sender = entry[1]
        return f"sending · {sender.sent} frames · {sender.connections()} receiver(s)"

    def shutdown(self) -> None:
        for uid in list(self._running):
            self._stop(uid)
