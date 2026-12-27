"""NDI input: source discovery and shared receivers.

`NDIFinder` discovers sources on the network in a background thread.
`NDIReceiverCapture` receives one source in its own thread and always keeps
only the newest frame (lowest latency); it is shared via the LiveHub so a
stream used by several clips/layers is received once.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, Signal

from lumina.inputs.live import HUB, SharedCapture
from lumina.ndi import lib as ndi
from lumina.playback.frames import BGRA, BGRX, FrameData, next_serial

log = logging.getLogger(__name__)


class NDIFinder(QObject):
    """Background discovery. `sources_changed` is emitted on the GUI thread."""

    sources_changed = Signal(list)
    _instance: "NDIFinder | None" = None

    def __init__(self):
        super().__init__()
        self._sources: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @classmethod
    def instance(cls) -> "NDIFinder":
        if cls._instance is None:
            cls._instance = NDIFinder()
        return cls._instance

    def start(self) -> bool:
        if self._thread is not None:
            return True
        lib = ndi.NDILib.get()
        if lib is None:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(lib,), name="ndi-find", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None

    def sources(self) -> list[str]:
        with self._lock:
            return list(self._sources)

    def _run(self, lib) -> None:
        create = ndi.NDIFindCreate(True, None, None)
        finder = lib.dll.NDIlib_find_create_v2(ctypes.byref(create))
        if not finder:
            log.warning("NDI finder could not be created")
            return
        try:
            while not self._stop.is_set():
                lib.dll.NDIlib_find_wait_for_sources(finder, 1000)
                count = ctypes.c_uint32(0)
                arr = lib.dll.NDIlib_find_get_current_sources(finder, ctypes.byref(count))
                names = sorted(arr[i].p_ndi_name.decode(errors="replace") for i in range(count.value))
                with self._lock:
                    changed = names != self._sources
                    self._sources = names
                if changed:
                    self.sources_changed.emit(names)
        finally:
            lib.dll.NDIlib_find_destroy(finder)


class NDIReceiverCapture(SharedCapture):
    def __init__(self, key: str, device: str):
        super().__init__(key)
        self.source_name = device
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False

    def start(self) -> None:
        lib = ndi.NDILib.get()
        if lib is None:
            self.error = ndi.NDILib.status()
            return
        self._thread = threading.Thread(target=self._run, args=(lib,), name=f"ndi-recv:{self.source_name}",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None

    def _resolve(self, lib) -> bytes | None:
        """Find the source's URL (connecting by name alone is unreliable)."""
        fc = ndi.NDIFindCreate(True, None, None)
        finder = lib.dll.NDIlib_find_create_v2(ctypes.byref(fc))
        if not finder:
            return None
        try:
            want = self.source_name.encode()
            while not self._stop.is_set():
                lib.dll.NDIlib_find_wait_for_sources(finder, 500)
                count = ctypes.c_uint32(0)
                arr = lib.dll.NDIlib_find_get_current_sources(finder, ctypes.byref(count))
                for i in range(count.value):
                    if arr[i].p_ndi_name == want:
                        return arr[i].p_url_address
                self.error = "Waiting for NDI source…"
        finally:
            lib.dll.NDIlib_find_destroy(finder)
        return None

    def _run(self, lib) -> None:
        url = self._resolve(lib)
        if url is None:
            return
        src = ndi.NDISource()
        src.p_ndi_name = self.source_name.encode()
        src.p_url_address = url
        # Not RGBX_RGBA: runtime 6.2.0.3 labels those frames RGBA but delivers the bytes as B,A,R,G
        # (check with tools/ndi_probe.py). BGRA is correct, and the engine uploads it directly.
        create = ndi.NDIRecvCreateV3(src, ndi.RECV_COLOR_BGRX_BGRA, ndi.RECV_BANDWIDTH_HIGHEST, False,
                                     b"Lumina")
        recv = lib.dll.NDIlib_recv_create_v3(ctypes.byref(create))
        if not recv:
            self.error = "Could not create NDI receiver"
            return
        video = ndi.NDIVideoFrameV2()
        t_count, n = time.perf_counter(), 0
        try:
            while not self._stop.is_set():
                kind = lib.dll.NDIlib_recv_capture_v3(recv, ctypes.byref(video), None, None, 100)
                if kind != ndi.FRAME_TYPE_VIDEO:
                    continue
                try:
                    w, h, stride = video.xres, video.yres, video.line_stride_in_bytes
                    if video.p_data and w > 0 and h > 0 and video.FourCC in (ndi.FOURCC_BGRA, ndi.FOURCC_BGRX):
                        buf = (ctypes.c_ubyte * (stride * h)).from_address(video.p_data)
                        arr = np.frombuffer(buf, np.uint8).reshape(h, stride).copy()
                        fmt = BGRA if video.FourCC == ndi.FOURCC_BGRA else BGRX
                        self.publish(FrameData(fmt, w, h, [arr], [stride // 4], pts=time.perf_counter(),
                                               full_range=True, serial=next_serial()))
                        self.connected, self.error = True, None
                        n += 1
                finally:
                    lib.dll.NDIlib_recv_free_video_v2(recv, ctypes.byref(video))
                now = time.perf_counter()
                if now - t_count >= 1.0:
                    self.fps, n, t_count = n / (now - t_count), 0, now
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            log.exception("NDI receiver failed")
        finally:
            lib.dll.NDIlib_recv_destroy(recv)


HUB.register_kind("ndi", NDIReceiverCapture)
