"""Cameras, USB cameras and capture cards via Qt Multimedia (Windows Media Foundation).

Every video capture device Windows exposes (webcams, USB cameras, capture cards
with Media Foundation drivers, virtual cameras such as OBS) is listed by
`list_cameras()`. Frames arrive on Qt's capture thread; NV12 / I420 / RGB32
buffers are copied as-is (colour conversion happens on the GPU). Other formats
(e.g. YUY2, MJPEG) fall back to QVideoFrame.toImage().

Show safety: a watchdog (0.5 s) reconnects a camera that was unplugged, reports an error or stops
delivering frames, and retries every RETRY_S until it is back. Meanwhile clips keep showing the last
frame (no black picture, nothing else stops).

Threading: QCamera.start()/stop() block for 100-400 ms on Windows. All QCamera / capture-session objects
and the watchdog therefore live in one shared "camera" thread with its own event loop; the GUI thread only
posts work there (run_in_camera_thread) and reads the published state, so opening, closing and
reconnecting a camera never stalls rendering.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot

from lumina.inputs.live import HUB, SharedCapture
from lumina.playback.frames import BGRA, BGRX, NV12, RGBA, RGBX, YUV420, FrameData, next_serial

log = logging.getLogger(__name__)

PREFERRED_SIZE = (1280, 720)

CONNECTING, LIVE, LOST, STOPPED = "connecting", "live", "signal lost", "stopped"
FIRST_FRAME_TIMEOUT_S = 8.0   # opening a camera can take a few seconds
NO_FRAME_S = 3.0              # running camera silent for this long -> reconnect
RETRY_S = 2.0
LINGER_S = 20.0           # keep running this long after the last clip lets go (column switches)
WATCHDOG_MS = 500


class CameraEvents(QObject):
    """Status changes of cameras (connected / lost / reconnected)."""
    changed = Signal(str)        # capture key


EVENTS = CameraEvents()


class _Dispatcher(QObject):
    """Lives in the camera thread; runs callables posted from any thread (queued connection)."""
    request = Signal(object)

    @Slot(object)
    def run(self, fn) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 - a failing camera must not take the thread down
            log.exception("camera thread task failed")


_thread: QThread | None = None
_dispatcher: _Dispatcher | None = None
_thread_lock = threading.Lock()


def _camera_thread() -> _Dispatcher:
    global _thread, _dispatcher
    with _thread_lock:
        if _thread is None:
            _thread = QThread()
            _thread.setObjectName("lumina-camera")
            _dispatcher = _Dispatcher()
            _dispatcher.moveToThread(_thread)
            _dispatcher.request.connect(_dispatcher.run, Qt.ConnectionType.QueuedConnection)
            _thread.start()
        return _dispatcher


def run_in_camera_thread(fn) -> None:
    """Run fn() in the camera thread (asynchronously, in posting order)."""
    _camera_thread().request.emit(fn)


def in_camera_thread() -> bool:
    return _thread is not None and QThread.currentThread() is _thread


def shutdown_camera_thread(timeout_ms: int = 5000) -> None:
    """Finish the queued camera work (stops), then end the thread. Called once at application exit."""
    global _thread, _dispatcher
    with _thread_lock:
        th, disp = _thread, _dispatcher
        _thread = _dispatcher = None
    if th is None:
        return
    disp.request.emit(lambda: QThread.currentThread().quit())
    if not th.wait(timeout_ms):
        log.warning("camera thread did not stop in time")


@dataclass
class CameraInfo:
    device: str          # stable id (Media Foundation symbolic link)
    name: str
    formats: list[tuple[int, int, float, str]]   # (w, h, max fps, pixel format)

    def best_size(self) -> tuple[int, int]:
        if not self.formats:
            return 0, 0
        w, h, *_ = _choose_format(self.formats)
        return w, h


def list_cameras() -> list[CameraInfo]:
    try:
        from PySide6.QtMultimedia import QMediaDevices
    except ImportError:
        return []
    cams = []
    for dev in QMediaDevices.videoInputs():
        fmts = [(f.resolution().width(), f.resolution().height(), float(f.maxFrameRate()), f.pixelFormat().name)
                for f in dev.videoFormats()]
        cams.append(CameraInfo(bytes(dev.id().data()).decode(errors="replace"), dev.description(), fmts))
    return cams


def _choose_format(formats):
    """Prefer NV12 (cheap upload), >= 25 fps, size closest to PREFERRED_SIZE without exceeding 1080p."""
    def score(f):
        w, h, fps, pix = f
        area_err = abs(w * h - PREFERRED_SIZE[0] * PREFERRED_SIZE[1]) / (PREFERRED_SIZE[0] * PREFERRED_SIZE[1])
        return (w * h > 1920 * 1080, fps < 24.5, pix not in ("Format_NV12", "Format_YUV420P"), area_err, -fps)
    return min(formats, key=score)


class _FrameReceiver(QObject):
    """Receives QVideoFrames on the capture thread (direct connection)."""

    def __init__(self, capture: "CameraCapture"):
        super().__init__()
        self.capture = capture

    def on_frame(self, frame) -> None:
        try:
            data = qvideoframe_to_framedata(frame)
        except Exception as exc:  # noqa: BLE001
            self.capture.error = str(exc)
            return
        if data is not None:
            self.capture.publish(data)


def qvideoframe_to_framedata(frame) -> FrameData | None:
    from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat

    if not frame.isValid():
        return None
    pf = frame.pixelFormat()
    P = QVideoFrameFormat.PixelFormat
    direct = {P.Format_NV12: NV12, P.Format_YUV420P: YUV420, P.Format_BGRA8888: BGRA, P.Format_BGRX8888: BGRX,
              P.Format_RGBA8888: RGBA, P.Format_RGBX8888: RGBX}
    fmt = direct.get(pf)
    w, h = frame.width(), frame.height()
    if fmt is None:
        img = frame.toImage()
        if img.isNull():
            return None
        from lumina.playback.image_source import qimage_to_rgba
        return FrameData.from_rgba(qimage_to_rgba(img), time.perf_counter())
    if not frame.map(QVideoFrame.MapMode.ReadOnly):
        return None
    try:
        planes, rows = [], []
        if fmt in (NV12, YUV420):
            ch = (h + 1) // 2
            heights = (h, ch) if fmt == NV12 else (h, ch, ch)
            px_bytes = (1, 2) if fmt == NV12 else (1, 1, 1)
            for i, (ph, pb) in enumerate(zip(heights, px_bytes)):
                bpl = frame.bytesPerLine(i)
                buf = np.frombuffer(frame.bits(i), np.uint8, count=bpl * ph)
                planes.append(buf.reshape(ph, bpl).copy())
                rows.append(bpl // pb)
        else:
            bpl = frame.bytesPerLine(0)
            buf = np.frombuffer(frame.bits(0), np.uint8, count=bpl * h)
            planes.append(buf.reshape(h, bpl).copy())
            rows.append(bpl // 4)
    finally:
        frame.unmap()
    sf = frame.surfaceFormat()
    full = sf.colorRange() == QVideoFrameFormat.ColorRange.ColorRange_Full
    cs = sf.colorSpace()
    bt709 = cs == QVideoFrameFormat.ColorSpace.ColorSpace_BT709 if cs != QVideoFrameFormat.ColorSpace.ColorSpace_Undefined \
        else (w >= 1280 or h >= 720)
    return FrameData(fmt, w, h, planes, rows, pts=time.perf_counter(), full_range=full, bt709=bt709,
                     serial=next_serial())


class CameraCapture(SharedCapture):
    """One running camera. start()/stop() are called on the GUI thread and return at once; everything that
    touches QCamera (_open, _close, _check, _on_error, _on_devices_changed) runs in the camera thread."""

    def __init__(self, key: str, device: str):
        super().__init__(key)
        self.device = device
        self.name = ""
        self._camera = None
        self._session = None
        self._sink = None
        self._receiver = _FrameReceiver(self)
        self.format_desc = ""
        self.state = CONNECTING
        self.last_frame_time = 0.0
        self.reconnects = 0
        self._opened_at = 0.0
        self._failed = False
        self._next_retry = 0.0
        self._watchdog: QTimer | None = None
        self._devices = None
        self._was_live = False
        self._stopping = False

    # --- status -------------------------------------------------------------
    def status_text(self) -> str:
        text = {CONNECTING: "connecting…", LIVE: "live", LOST: "signal lost – reconnecting",
                STOPPED: "stopped"}[self.state]
        if self.state == LIVE and self.format_desc:
            text += f" · {self.format_desc}"
        elif self.error and self.state != LIVE:
            text += f" ({self.error})"
        if self.reconnects:
            text += f" · {self.reconnects} reconnect{'s' if self.reconnects != 1 else ''}"
        return text

    def status_short(self) -> str:
        return {CONNECTING: "connecting…", LIVE: "live", LOST: "signal lost", STOPPED: "stopped"}[self.state]

    def _set_state(self, state: str, error: str | None = None) -> None:
        changed = state != self.state or error != self.error
        self.state, self.error = state, error
        if changed:
            EVENTS.changed.emit(self.key)

    def publish(self, frame) -> None:
        super().publish(frame)
        self.last_frame_time = time.perf_counter()

    # --- lifecycle (GUI thread) ------------------------------------------------
    def start(self) -> None:
        from PySide6.QtMultimedia import QMediaDevices
        self._stopping = False
        # device notifications arrive on the GUI thread; the work happens in the camera thread
        self._devices = QMediaDevices()
        self._devices.videoInputsChanged.connect(self._post_devices_changed)
        run_in_camera_thread(self._start_in_thread)

    def _post_devices_changed(self) -> None:
        run_in_camera_thread(self._on_devices_changed)

    def stop(self) -> None:
        self._stopping = True
        if self._devices is not None:
            try:
                self._devices.videoInputsChanged.disconnect(self._post_devices_changed)
            except (RuntimeError, TypeError):
                pass
            self._devices = None
        self.state = STOPPED
        if _thread is not None:
            run_in_camera_thread(self._stop_in_thread)
        else:
            self._stop_in_thread()

    # --- camera thread ---------------------------------------------------------
    def _start_in_thread(self) -> None:
        if self._stopping:
            return
        self._open()
        self._watchdog = QTimer()
        self._watchdog.setInterval(WATCHDOG_MS)
        self._watchdog.timeout.connect(self._check)
        self._watchdog.start()

    def _stop_in_thread(self) -> None:
        if self._watchdog is not None:
            self._watchdog.stop()
            self._watchdog = None
        self._close()
        self.state = STOPPED

    def _find_device(self):
        from PySide6.QtMultimedia import QMediaDevices
        return next((d for d in QMediaDevices.videoInputs()
                     if bytes(d.id().data()).decode(errors="replace") == self.device), None)

    def _open(self) -> bool:
        from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QVideoSink

        dev = self._find_device()
        if dev is None:
            self._set_state(LOST if self._was_live else CONNECTING, "camera not connected")
            return False
        self.name = dev.description()
        cam = QCamera(dev)
        fmts = list(dev.videoFormats())
        if fmts:
            info = [(f.resolution().width(), f.resolution().height(), float(f.maxFrameRate()), f.pixelFormat().name)
                    for f in fmts]
            chosen = fmts[info.index(_choose_format(info))]
            cam.setCameraFormat(chosen)
            self.format_desc = f"{chosen.resolution().width()}×{chosen.resolution().height()} " \
                               f"@ {chosen.maxFrameRate():.0f} fps {chosen.pixelFormat().name[7:]}"
        session = QMediaCaptureSession()
        sink = QVideoSink()
        session.setCamera(cam)
        session.setVideoSink(sink)
        sink.videoFrameChanged.connect(self._receiver.on_frame, Qt.ConnectionType.DirectConnection)
        cam.errorOccurred.connect(lambda _e, msg: self._on_error(msg))
        self._failed = False
        self._opened_at = time.perf_counter()
        cam.start()
        self._camera, self._session, self._sink = cam, session, sink
        log.info("Camera %s: %s", dev.description(), self.format_desc)
        return True

    def _on_error(self, msg: str) -> None:
        self._failed = True
        self.error = msg
        log.warning("Camera error (%s): %s", self.name or self.device, msg)

    def _on_devices_changed(self) -> None:
        if self._camera is not None and self._find_device() is None:
            log.warning("Camera %s was disconnected", self.name or self.device)
            self._lost("camera disconnected")
        elif self._camera is None:
            self._next_retry = 0.0          # a device appeared: try right away
            self._check()

    def _lost(self, reason: str) -> None:
        self._close()
        self._set_state(LOST, reason)
        self._next_retry = time.perf_counter() + 0.5

    def _check(self) -> None:
        """Watchdog: reconnect lost / silent cameras (camera thread)."""
        if self._stopping:
            return
        try:
            now = time.perf_counter()
            if self._camera is None:
                if now >= self._next_retry:
                    if self._open():
                        self.reconnects += 1 if self._was_live else 0
                        log.info("Camera %s: reconnecting", self.name or self.device)
                    else:
                        self._next_retry = now + RETRY_S
                return
            got_frame = self.last_frame_time > self._opened_at
            if got_frame and now - self.last_frame_time < NO_FRAME_S and not self._failed:
                if self.state != LIVE:
                    log.info("Camera %s: live", self.name or self.device)
                self._was_live = True
                self._set_state(LIVE, None)
                return
            limit = NO_FRAME_S if got_frame else FIRST_FRAME_TIMEOUT_S
            since = now - (self.last_frame_time if got_frame else self._opened_at)
            if self._failed or since > limit:
                reason = self.error if self._failed and self.error else \
                    ("no frames" if got_frame else "camera does not start")
                log.warning("Camera %s: %s – reconnecting", self.name or self.device, reason)
                self._lost(reason)
        except Exception:  # noqa: BLE001  (the watchdog must keep running)
            log.exception("camera watchdog failed")

    def _close(self) -> None:
        if self._camera is not None:
            try:
                self._sink.videoFrameChanged.disconnect(self._receiver.on_frame)
            except (RuntimeError, TypeError):
                pass
            self._camera.stop()
            self._session.setCamera(None)
            self._session.setVideoSink(None)
        self._camera = self._session = self._sink = None


HUB.register_kind("camera", CameraCapture, linger_s=LINGER_S)
