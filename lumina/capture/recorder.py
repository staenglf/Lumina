"""Recording of the final output, the composition or individual layers to video files.

Frames come from FrameTaps (asynchronous GPU readback through PBOs, see
render/engine.py) and are encoded by PyAV/FFmpeg in one worker thread per
file, so the render loop only pays for a texture copy. Several sources can be
recorded at the same time (one file each).

Timing: each frame's pts is its wall-clock time since the start minus pauses,
so the file plays back in real time even if frames are dropped; gaps are
filled by repeating the previous frame. Audio (optional) is the internal
playback mix, taken from the AudioEngine and encoded as AAC.

Encoders: H.264 tries hardware encoders first (Intel QSV, NVIDIA NVENC, AMD
AMF) and falls back to libx264; ProRes 422 / HQ and HAP are available in MOV.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

from lumina.capture.tap import FrameTap

log = logging.getLogger(__name__)

FORMATS = {               # label -> (extension, codec key)
    "MP4 (H.264)": ("mp4", "h264"),
    "MOV (H.264)": ("mov", "h264"),
    "MKV (H.264)": ("mkv", "h264"),
    "MOV (ProRes 422)": ("mov", "prores"),
    "MOV (ProRes 422 HQ)": ("mov", "prores_hq"),
    "MOV (HAP)": ("mov", "hap"),
}
QUALITIES = ("Low", "Medium", "High", "Very High")
_CRF = {"Low": 28, "Medium": 23, "High": 19, "Very High": 15}
_BPP = {"Low": 0.05, "Medium": 0.1, "High": 0.18, "Very High": 0.3}     # bits per pixel (hardware encoders)
H264_ENCODERS = ("h264_qsv", "h264_nvenc", "h264_amf", "libx264")

SOURCE_LABELS = {"output": "Final Output", "composition": "Composition"}


@dataclass
class RecordSettings:
    folder: str = ""
    name: str = "Lumina"                 # file name prefix; a timestamp is appended
    sources: list = field(default_factory=lambda: ["output"])    # output | composition | layer:<uid>
    format: str = "MP4 (H.264)"
    quality: str = "High"
    fps: float = 30.0
    width: int = 0                       # 0 = source resolution
    height: int = 0
    audio: bool = True
    encoder: str = "auto"                # auto | one of H264_ENCODERS

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "RecordSettings":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


def default_folder() -> str:
    base = Path.home() / "Videos"
    return str((base if base.exists() else Path.home()) / "Lumina Recordings")


class RecordSettingsModel(QObject):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = RecordSettings(folder=default_folder())

    def set(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self.settings, k, v)
        self.changed.emit()

    def to_dict(self) -> dict:
        return self.settings.to_dict()

    def load_dict(self, d: dict | None) -> None:
        self.settings = RecordSettings.from_dict(d)
        if not self.settings.folder:
            self.settings.folder = default_folder()
        self.changed.emit()


# ------------------------------------------------------------------------- encoders
_probe_cache: dict[str, bool] = {}


def encoder_works(name: str) -> bool:
    """True if FFmpeg can actually open this encoder on this machine (cached)."""
    if name in _probe_cache:
        return _probe_cache[name]
    ok = False
    try:
        import io

        import av
        buf = io.BytesIO()
        with av.open(buf, "w", format="mp4") as c:
            s = c.add_stream(name, rate=30)
            s.codec_context.width, s.codec_context.height = 256, 144
            s.codec_context.pix_fmt = "nv12" if name in ("h264_qsv", "h264_nvenc", "h264_amf") else "yuv420p"
            frame = av.VideoFrame.from_ndarray(np.zeros((144, 256, 3), np.uint8), format="rgb24")
            for _ in range(3):
                for p in s.encode(frame):
                    c.mux(p)
            for p in s.encode():
                c.mux(p)
        ok = True
    except Exception as exc:  # noqa: BLE001
        log.debug("encoder %s unavailable: %s", name, exc)
    _probe_cache[name] = ok
    return ok


def pick_h264_encoder(preferred: str = "auto") -> str:
    if preferred != "auto" and encoder_works(preferred):
        return preferred
    for name in H264_ENCODERS:
        if encoder_works(name):
            return name
    return "mpeg4"


def warm_up() -> None:
    """Probe the H.264 encoders in a background thread (opening QSV takes seconds the first time)."""
    threading.Thread(target=pick_h264_encoder, name="encoder-probe", daemon=True).start()


def _configure_video(stream, codec_key: str, encoder: str, w: int, h: int, fps: float, quality: str) -> None:
    cc = stream.codec_context
    cc.width, cc.height = w, h
    if codec_key == "h264":
        cc.pix_fmt = "nv12"               # frames arrive as NV12 converted on the GPU (FrameTap.nv12)
        cc.colorspace, cc.color_primaries, cc.color_trc, cc.color_range = 1, 1, 1, 1   # BT.709, limited
        if encoder == "libx264":
            cc.options = {"crf": str(_CRF[quality]), "preset": "veryfast", "tune": "zerolatency"}
        else:
            cc.bit_rate = int(w * h * fps * _BPP[quality])
            cc.options = {"preset": "fast"} if encoder == "h264_qsv" else {}
        cc.gop_size = int(max(1, fps * 2))
    elif codec_key in ("prores", "prores_hq"):
        cc.pix_fmt = "yuv422p10le"
        cc.options = {"profile": "3" if codec_key == "prores_hq" else "2"}
    elif codec_key == "hap":
        cc.pix_fmt = "rgb0"
        cc.options = {"format": "hap"}


class Recording:
    """One file being written by its own encoder thread.

    The encoder is opened right away (hardware encoders can take more than a
    second to initialise); `ready` is set once frames can be accepted, so the
    manager only starts capturing then and no frames are lost at the start.
    """

    def __init__(self, path: str, source: str, settings: RecordSettings, fps: float, size: tuple[int, int]):
        self.path = path
        self.source = source
        self.settings = settings
        self.fps = fps
        ext, self.codec_key = FORMATS.get(settings.format, ("mp4", "h264"))
        self.encoder = (pick_h264_encoder(settings.encoder) if self.codec_key == "h264" else
                        {"prores": "prores_ks", "prores_hq": "prores_ks", "hap": "hap"}[self.codec_key])
        w, h = int(size[0]), int(size[1])
        self.size = (max(2, w - w % 2), max(2, h - h % 2))
        self.nv12 = self.codec_key == "h264"      # GPU colour conversion; ProRes/HAP take RGBA
        self.frames = 0
        self.duplicated = 0
        self.dropped = 0
        self.audio_samples = 0
        self.error = ""
        self.ready = threading.Event()
        self._q: queue.Queue = queue.Queue(maxsize=max(8, int(fps)))      # ~1 s of video
        self._aq: queue.SimpleQueue = queue.SimpleQueue()                  # audio never evicts video
        self._paused_total = 0.0
        self._pause_start: float | None = None
        self._t0: float | None = None
        self._thread = threading.Thread(target=self._run, name=f"rec:{source}", daemon=True)
        self._thread.start()

    # --- producer side (render / audio thread) --------------------------------
    def elapsed(self, now: float | None = None) -> float:
        if self._t0 is None:
            return 0.0
        now = now or time.perf_counter()
        paused = self._paused_total + ((now - self._pause_start) if self._pause_start else 0.0)
        return max(0.0, now - self._t0 - paused)

    def push_video(self, arr: np.ndarray, t: float) -> None:
        if self._pause_start is not None or not self.ready.is_set():
            return
        if self._t0 is None:
            self._t0 = t
        try:
            self._q.put_nowait(("v", arr, self.elapsed(t)))
        except queue.Full:
            self.dropped += 1

    def push_audio(self, block: np.ndarray) -> None:
        if self._pause_start is not None or self._t0 is None:
            return
        self._aq.put(block.copy())

    def pause(self) -> None:
        if self._pause_start is None:
            self._pause_start = time.perf_counter()

    def resume(self) -> None:
        if self._pause_start is not None:
            self._paused_total += time.perf_counter() - self._pause_start
            self._pause_start = None

    @property
    def paused(self) -> bool:
        return self._pause_start is not None

    def stop(self, timeout: float = 15.0) -> None:
        self._q.put(("stop", None, 0.0))
        self._thread.join(timeout)

    # --- encoder thread ---------------------------------------------------------
    def _open(self):
        import av
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        container = av.open(self.path, "w")
        vstream = container.add_stream(self.encoder, rate=Fraction(self.fps).limit_denominator(1001))
        _configure_video(vstream, self.codec_key, self.encoder, self.size[0], self.size[1], self.fps,
                         self.settings.quality)
        vstream.codec_context.open()             # initialise the (hardware) encoder now
        astream = None
        if self.settings.audio and self.codec_key != "hap":
            astream = container.add_stream("aac", rate=48000)
            astream.codec_context.layout = "stereo"
            astream.codec_context.bit_rate = 192000
        return container, vstream, astream

    def _write_audio(self, container, astream) -> None:
        import av
        while True:
            try:
                data = self._aq.get_nowait()
            except queue.Empty:
                return
            if astream is None:
                continue
            block = np.ascontiguousarray(data.astype(np.float32).reshape(1, -1))
            af = av.AudioFrame.from_ndarray(block, format="flt", layout="stereo")
            af.sample_rate = 48000
            af.pts = self.audio_samples
            self.audio_samples += data.shape[0]
            for p in astream.encode(af):
                container.mux(p)

    def _run(self) -> None:
        import av
        container = vstream = astream = None
        last = None
        next_pts = 0
        w, h = self.size
        try:
            container, vstream, astream = self._open()
            self.ready.set()
            while True:
                try:
                    kind, data, ts = self._q.get(timeout=0.05)
                except queue.Empty:
                    self._write_audio(container, astream)
                    continue
                if kind == "stop":
                    break
                self._write_audio(container, astream)
                if data.ndim == 2:                        # NV12 from a GPU tap
                    if data.shape != (h * 3 // 2, w):
                        self.dropped += 1                 # unexpected size (source changed)
                        continue
                    frame = av.VideoFrame.from_ndarray(data, format="nv12")
                    frame.colorspace, frame.color_range = 1, 1
                else:                                     # RGBA (ProRes/HAP taps, direct callers)
                    if data.shape[0] < h or data.shape[1] < w:
                        self.dropped += 1
                        continue
                    frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(data[:h, :w]), format="rgba")
                target = int(round(ts * self.fps))
                if target < next_pts - 1:                 # more than one frame early: real surplus
                    self.dropped += 1
                    continue                              # (one frame of jitter is absorbed)
                while last is not None and next_pts < target:   # fill gaps -> real-time duration
                    last.pts = next_pts
                    for p in vstream.encode(last):
                        container.mux(p)
                    next_pts += 1
                    self.duplicated += 1
                frame.pts = next_pts
                for p in vstream.encode(frame):
                    container.mux(p)
                next_pts += 1
                self.frames += 1
                last = frame
            self._write_audio(container, astream)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            log.exception("Recording %s failed", self.path)
        finally:
            self.ready.set()
            try:
                if container is not None:
                    if vstream is not None:
                        for p in vstream.encode():
                            container.mux(p)
                    if astream is not None:
                        for p in astream.encode():
                            container.mux(p)
                    container.close()
            except Exception as exc:  # noqa: BLE001
                self.error = self.error or str(exc)
                log.exception("Finishing %s failed", self.path)


class RecordManager(QObject):
    """Start / pause / stop recordings of the sources configured in RecordSettings."""

    state_changed = Signal(str)          # idle | starting | recording | paused
    finished = Signal(list)              # paths written

    def __init__(self, session, engine, audio_engine=None, parent=None):
        super().__init__(parent)
        self.session = session
        self.model: RecordSettingsModel = session.recording
        self.engine = engine
        self.audio_engine = audio_engine
        self._recs: list[tuple[Recording, FrameTap]] = []
        self.state = "idle"
        self.last_error = ""
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._check_errors)
        self._ready_timer = QTimer(self)
        self._ready_timer.setInterval(15)
        self._ready_timer.timeout.connect(self._check_ready)
        warm_up()

    @property
    def recordings(self) -> list[Recording]:
        return [r for r, _ in self._recs]

    def _source_name(self, source: str) -> str:
        if source.startswith("layer:"):
            layer = self.session.layers.get(source[6:])
            return f"Layer-{layer.name}" if layer else "Layer"
        return SOURCE_LABELS.get(source, source).replace(" ", "")

    def start(self) -> list[str]:
        if self.state != "idle":
            return [r.path for r in self.recordings]
        s = self.model.settings
        ext = FORMATS.get(s.format, ("mp4", "h264"))[0]
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        folder = s.folder or default_folder()
        os.makedirs(folder, exist_ok=True)
        sources = [src for src in s.sources if src in ("output", "composition") or
                   (src.startswith("layer:") and self.session.layers.get(src[6:]) is not None)]
        if not sources:
            sources = ["composition"]
        size = (int(s.width), int(s.height)) if s.width > 0 and s.height > 0 else \
            tuple(int(v) for v in self.session.composition_size)
        paths = []
        for src in sources:
            safe = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in self._source_name(src))
            path = os.path.join(folder, f"{s.name}_{stamp}_{safe}.{ext}")
            cfg = RecordSettings.from_dict(s.to_dict())
            cfg.audio = bool(s.audio and self.audio_engine is not None)
            rec = Recording(path, src, cfg, float(s.fps), size)
            tap = FrameTap(src, rec.push_video, rec.size[0], rec.size[1], float(s.fps), bgra=False, opaque=True,
                           nv12=rec.nv12)
            self._recs.append((rec, tap))
            paths.append(path)
            log.info("Recording %s -> %s (%s, %dx%d)", src, path, rec.encoder, *rec.size)
        self.state = "starting"           # taps are attached once every encoder is open
        self.last_error = ""
        self._ready_timer.start()
        self.state_changed.emit(self.state)
        return paths

    def _check_ready(self) -> None:
        if self.state != "starting":
            self._ready_timer.stop()
            return
        if not all(rec.ready.is_set() for rec, _ in self._recs):
            return
        self._ready_timer.stop()
        for rec, tap in self._recs:
            self.engine.add_tap(tap)
        if self.audio_engine is not None and self.model.settings.audio:
            self.audio_engine.add_tap(self._on_audio)
        self.state = "recording"
        self._timer.start()
        self.state_changed.emit(self.state)

    def wait_started(self, timeout: float = 10.0) -> bool:
        """Block (processing nothing) until all encoders are open; for scripts and tests."""
        end = time.time() + timeout
        while self.state == "starting" and time.time() < end:
            if all(rec.ready.is_set() for rec, _ in self._recs):
                self._check_ready()
                break
            time.sleep(0.01)
        return self.state == "recording"

    def _on_audio(self, block: np.ndarray) -> None:
        for rec, _ in self._recs:
            rec.push_audio(block)

    def pause(self) -> None:
        if self.state == "recording":
            for rec, _ in self._recs:
                rec.pause()
            self.state = "paused"
            self.state_changed.emit(self.state)

    def resume(self) -> None:
        if self.state == "paused":
            for rec, _ in self._recs:
                rec.resume()
            self.state = "recording"
            self.state_changed.emit(self.state)

    def toggle_pause(self) -> None:
        if self.state == "paused":
            self.resume()
        elif self.state == "recording":
            self.pause()

    def stop(self) -> list[str]:
        if self.state == "idle":
            return []
        self._ready_timer.stop()
        if self.audio_engine is not None:
            self.audio_engine.remove_tap(self._on_audio)
        for rec, tap in self._recs:
            self.engine.remove_tap(tap)
        paths = []
        for rec, _ in self._recs:
            rec.stop()
            if rec.error:
                self.last_error = rec.error
            paths.append(rec.path)
        self._recs.clear()
        self._timer.stop()
        self.state = "idle"
        self.state_changed.emit(self.state)
        self.finished.emit(paths)
        return paths

    def elapsed(self) -> float:
        return self._recs[0][0].elapsed() if self._recs else 0.0

    def stats(self) -> str:
        if not self._recs:
            return "idle"
        if self.state == "starting":
            return "opening encoder…"
        r = self._recs[0][0]
        t = self.elapsed()
        dropped = sum(x.dropped for x, _ in self._recs)
        return (f"{int(t // 60):02d}:{t % 60:04.1f} · {len(self._recs)} file(s) · {r.encoder} · "
                f"{r.frames} frames" + (f" · {dropped} dropped" if dropped else ""))

    def _check_errors(self) -> None:
        for rec, _ in self._recs:
            if rec.error:
                self.last_error = rec.error
                log.warning("Recording error: %s", rec.error)
                self.stop()
                return

    def shutdown(self) -> None:
        self.stop()
