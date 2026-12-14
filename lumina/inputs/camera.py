"""Cameras, USB cameras and capture cards via Qt Multimedia (Windows Media Foundation).

Every video capture device Windows exposes (webcams, USB cameras, capture cards
with Media Foundation drivers, virtual cameras such as OBS) is listed by
`list_cameras()`. Frames arrive on Qt's capture thread; NV12 / I420 / RGB32
buffers are copied as-is (colour conversion happens on the GPU). Other formats
(e.g. YUY2, MJPEG) fall back to QVideoFrame.toImage().
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QObject, Qt

from lumina.inputs.live import HUB, SharedCapture
from lumina.playback.frames import BGRA, BGRX, NV12, RGBA, RGBX, YUV420, FrameData, next_serial

log = logging.getLogger(__name__)

PREFERRED_SIZE = (1280, 720)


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
    """One running camera. Must be created/started/stopped on the GUI thread."""

    def __init__(self, key: str, device: str):
        super().__init__(key)
        self.device = device
        self._camera = None
        self._session = None
        self._sink = None
        self._receiver = _FrameReceiver(self)
        self.format_desc = ""

    def start(self) -> None:
        from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QVideoSink

        dev = next((d for d in QMediaDevices.videoInputs()
                    if bytes(d.id().data()).decode(errors="replace") == self.device), None)
        if dev is None:
            self.error = "Camera not connected"
            log.warning("Camera %s not found", self.device)
            return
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
        cam.start()
        self._camera, self._session, self._sink = cam, session, sink
        log.info("Camera %s: %s", dev.description(), self.format_desc)

    def _on_error(self, msg: str) -> None:
        self.error = msg
        log.warning("Camera error (%s): %s", self.device, msg)

    def stop(self) -> None:
        if self._camera is not None:
            try:
                self._sink.videoFrameChanged.disconnect(self._receiver.on_frame)
            except (RuntimeError, TypeError):
                pass
            self._camera.stop()
            self._session.setCamera(None)
            self._session.setVideoSink(None)
        self._camera = self._session = self._sink = None


HUB.register_kind("camera", CameraCapture)
