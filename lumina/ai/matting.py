"""Person matting for live inputs (Robust Video Matting, MobileNetV3, ONNX Runtime + DirectML).

The render thread calls `MATTING.submit(key, frame, rate)` once per tick and live input and gets back the
latest finished MatteResult: a camera frame TOGETHER with the mask that was computed from exactly this
frame, or None while there is nothing usable (model missing, warming up, failed, not responding). submit()
only swaps references under a lock; it never waits for the network.

One worker thread serves all inputs. Every input has a one-frame mailbox, a newer frame replaces a waiting
one, so the delay cannot grow. Clips that share a camera share the result (and the GPU upload).

Failures: any exception drops the ONNX session, submit() returns None (the effect then shows the original
picture or nothing) and the session is rebuilt with growing pauses. A run that hangs is detected by the age
of the result. Not covered: a crash inside the graphics driver itself takes the whole process down.

The model is NOT part of Lumina (Robust Video Matting is GPL-3.0). It is searched in LUMINA_RVM_MODEL,
%APPDATA%\\Lumina\\models and <app>\\models; tools/get_matting_model.py downloads it.

Timing (Intel Iris Plus, 848x480, fp16): 36-48 ms alone, ~60 ms while Lumina renders on the same GPU.
The very first run compiles the DirectML shaders and can take more than half a minute.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal

from lumina.core.paths import app_dir, user_data_dir
from lumina.playback.frames import BGRA, BGRX, GRAY, NV12, RGBA, RGBX, YUV420, FrameData, next_serial

log = logging.getLogger(__name__)

MODEL_NAME = "rvm_mobilenetv3_fp16.onnx"
# Fixed network input sizes: DirectML recompiles its shaders for every new size (up to ~40 s).
INPUT_SIZES = ((848, 480), (640, 480), (480, 848), (480, 640))
INNER_SIZE = 318               # long side of the network's coarse pass (848 * 0.375)
LIFT_TARGET, LIFT_MAX = 0.7, 8.0   # dark pictures are brightened to this level for the network only
STALE_S = 1.5                  # newer frame submitted, but no new mask for this long -> not usable
IDLE_S = 1.0                   # input not submitted for this long -> forget it / restart its history
RETRY_DELAYS = (2.0, 5.0, 10.0, 30.0)
STATS_S = 1.0

IDLE, LOADING, WARMUP, RUNNING, NO_MODEL, ERROR = "idle", "loading", "warmup", "running", "no model", "error"


class ModelMissing(RuntimeError):
    pass


def model_folder() -> Path:
    """Where users put the model file (survives updates of the program folder)."""
    return user_data_dir() / "models"


def find_model() -> Path | None:
    override = os.environ.get("LUMINA_RVM_MODEL")
    candidates = [Path(override)] if override else [model_folder() / MODEL_NAME, app_dir() / "models" / MODEL_NAME]
    return next((p for p in candidates if p.is_file()), None)


def input_size(width: int, height: int) -> tuple[int, int]:
    """The fixed network input size whose aspect ratio is closest to the picture's."""
    aspect = np.log(max(width, 1) / max(height, 1))
    return min(INPUT_SIZES, key=lambda s: abs(np.log(s[0] / s[1]) - aspect))


_AV_FORMATS = {YUV420: "yuv420p", NV12: "nv12", RGBA: "rgba", RGBX: "rgba", BGRA: "bgra", BGRX: "bgra"}


def frame_to_rgb(frame: FrameData, size: tuple[int, int]) -> np.ndarray:
    """Scaled RGB picture (h, w, 3, uint8, full range) of a decoded frame; swscale runs without the GIL."""
    import av
    w, h = frame.width & ~1, frame.height & ~1
    if frame.fmt in (YUV420, NV12):
        planes = [frame.planes[0][:h, :w].reshape(-1)]
        cw = w if frame.fmt == NV12 else w // 2
        planes += [p[:h // 2, :cw].reshape(-1) for p in frame.planes[1:]]
        arr = np.concatenate(planes).reshape(h * 3 // 2, w)
    else:
        arr = np.ascontiguousarray(frame.planes[0].reshape(frame.height, -1, 4)[:h, :w])
    picture = av.VideoFrame.from_ndarray(arr, format=_AV_FORMATS[frame.fmt])
    out = picture.reformat(size[0], size[1], "rgb24", src_colorspace="ITU709" if frame.bt709 else "ITU601",
                           src_color_range="JPEG" if frame.full_range else "MPEG", dst_color_range="JPEG",
                           interpolation="BILINEAR")
    return out.to_ndarray()


def lift_gain(rgb: np.ndarray) -> float:
    """Brightness factor for the network input: dark club pictures cost a lot of mask quality. 1 = bright enough."""
    bright = float(np.percentile(rgb[::8, ::8].max(axis=-1), 95)) / 255.0
    return min(max(LIFT_TARGET / max(bright, 1e-3), 1.0), LIFT_MAX)


def brighten(rgb: np.ndarray, gain: float) -> np.ndarray:
    if gain < 1.02:
        return rgb
    return np.minimum(np.arange(256) * gain, 255.0).astype(np.uint8)[rgb]


class RvmBackend:
    """The ONNX session. `run` returns (mask uint8 (h, w), recurrent state for the next frame)."""

    def __init__(self, path: Path | None = None):
        path = path or find_model()
        if path is None:
            raise ModelMissing(f"model file missing: put {MODEL_NAME} into {model_folder()}")
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
        options = ort.SessionOptions()
        options.enable_mem_pattern = False                 # both required by DirectML
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = 2                   # CPU part: leave cores for the video decoders
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        providers = ["CPUExecutionProvider"]
        if "DmlExecutionProvider" in ort.get_available_providers() and os.environ.get("LUMINA_MATTING_CPU") != "1":
            providers.insert(0, "DmlExecutionProvider")
        self._session = ort.InferenceSession(str(path), options, providers=providers)
        self.device = "GPU" if self._session.get_providers()[0] == "DmlExecutionProvider" else "CPU"
        self._dtype = np.float16 if "float16" in self._session.get_inputs()[0].type else np.float32
        self._lut = (np.arange(256, dtype=np.float32) / 255.0).astype(self._dtype)     # much faster than astype
        self._start = [np.zeros((1, 1, 1, 1), self._dtype)] * 4

    def run(self, rgb: np.ndarray, state):
        h, w = rgb.shape[:2]
        r = state or self._start
        out = self._session.run(["pha", "r1o", "r2o", "r3o", "r4o"], {
            "src": self._lut[rgb.transpose(2, 0, 1)][None], "r1i": r[0], "r2i": r[1], "r3i": r[2], "r4i": r[3],
            "downsample_ratio": np.array([min(1.0, INNER_SIZE / max(w, h))], np.float32)})
        alpha = out[0][0, 0].astype(np.float32)
        if not np.isfinite(alpha).all():
            raise RuntimeError("the model returned invalid values")
        return (np.clip(alpha, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8), out[1:]


@dataclass(frozen=True)
class MatteResult:
    frame: FrameData          # the picture ...
    mask: FrameData           # ... and the mask computed from it (GRAY)
    time: float               # when it was finished (perf_counter)


class _Stream:
    def __init__(self):
        self.pending: FrameData | None = None
        self.submitted_serial = -1
        self.last_submit = 0.0
        self.waiting_since = 0.0     # first frame submitted after the last result
        self.period = 0.0
        self.next_due = 0.0
        self.state = None            # recurrent network state
        self.size = None
        self.gain = 0.0              # smoothed brightness factor (0 = not measured yet)
        self.result: MatteResult | None = None


class MattingEvents(QObject):
    changed = Signal()               # status text changed (emitted from the worker, delivered queued)


class MattingService:
    def __init__(self, backend_factory=RvmBackend):
        self.backend_factory = backend_factory
        self.events = MattingEvents()
        self.state = IDLE
        self.detail = ""
        self.device = ""
        self.rate = 0.0              # masks per second
        self.run_ms = 0.0
        self.runs = 0
        self._lock = threading.Condition()
        self._streams: dict[str, _Stream] = {}
        self._thread: threading.Thread | None = None
        self._stop = False
        self._warm_request = False

    # --- render thread --------------------------------------------------------
    def submit(self, key: str, frame: FrameData | None, max_rate: float = 30.0) -> MatteResult | None:
        """Hand over the newest frame of a live input; returns the latest usable picture + mask."""
        now = time.perf_counter()
        with self._lock:
            stream = self._streams.get(key)
            if stream is None:
                stream = self._streams[key] = _Stream()
            elif now - stream.last_submit > IDLE_S:         # was not shown for a while: old mask, old history
                stream.result = stream.state = None
                stream.waiting_since = 0.0
            stream.last_submit = now
            stream.period = 1.0 / max(1.0, float(max_rate))
            if frame is not None and frame.serial != stream.submitted_serial:
                stream.submitted_serial = frame.serial
                stream.pending = frame
                if not stream.waiting_since:
                    stream.waiting_since = now
                self._ensure_thread()
                self._lock.notify()
            if stream.waiting_since and now - stream.waiting_since > STALE_S:
                return None
            return stream.result if self.state == RUNNING else None

    def warm_up(self) -> None:
        """Load the model and compile its shaders in the background (a project uses the effect)."""
        with self._lock:
            if self.state == IDLE and not self._warm_request:
                self._warm_request = True
                self._ensure_thread()
                self._lock.notify()

    def status_text(self) -> str:
        if self.state == RUNNING:
            now = time.perf_counter()
            with self._lock:
                hanging = any(s.waiting_since and now - s.waiting_since > STALE_S and now - s.last_submit < IDLE_S
                              for s in self._streams.values())
            if hanging:
                return "model is not responding"
            text = f"running on {self.device}"
            return text + (f" · {self.rate:.0f} masks/s · {self.run_ms:.0f} ms" if self.rate else "")
        return {IDLE: "not running (starts when a live clip uses it)", LOADING: "loading model…",
                WARMUP: "preparing model… (the first time can take a minute)",
                NO_MODEL: self.detail, ERROR: f"model failed, retrying ({self.detail})"}[self.state]

    def shutdown(self, timeout: float = 3.0) -> None:
        with self._lock:
            self._stop = True
            self._lock.notify()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                log.warning("Matting thread did not stop in time")

    # --- worker thread ------------------------------------------------------------
    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop = False
            self._thread = threading.Thread(target=self._loop, name="matting", daemon=True)
            self._thread.start()

    def _set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            if state != self.state:
                (log.warning if state in (ERROR, NO_MODEL) else log.info)(
                    "Person matting: %s%s", state, f" ({detail})" if detail else "")
            self.state, self.detail = state, detail
            self.events.changed.emit()

    def _next_job(self):
        """Wait for work: (stream, frame), "warm" or None (stop). Longest waiting input first."""
        with self._lock:
            while not self._stop:
                now = time.perf_counter()
                for key in [k for k, s in self._streams.items() if now - s.last_submit > IDLE_S]:
                    del self._streams[key]                  # releases the frames of closed inputs
                due = [s for s in self._streams.values() if s.pending is not None]
                if due:
                    stream = min(due, key=lambda s: s.next_due)
                    wait = stream.next_due - now
                    if wait <= 0:
                        frame, stream.pending = stream.pending, None
                        stream.next_due = max(stream.next_due + stream.period, now)
                        self._warm_request = False
                        return stream, frame
                elif self._warm_request:
                    self._warm_request = False
                    return "warm"
                else:
                    wait = IDLE_S if self._streams else None
                self._lock.wait(wait)
            return None

    def _pause(self, seconds: float) -> None:
        with self._lock:
            self._lock.wait_for(lambda: self._stop, seconds)

    def _loop(self) -> None:
        backend, warm, failures = None, set(), 0
        count, t_count, busy = 0, time.perf_counter(), 0.0
        while True:
            job = self._next_job()
            if job is None:
                break
            try:
                if backend is None:
                    self._set_state(LOADING)
                    backend, warm = self.backend_factory(), set()
                    self.device = getattr(backend, "device", "")
                if job == "warm":
                    size = INPUT_SIZES[0]
                    self._warm(backend, size, warm)
                    self._set_state(RUNNING)
                    continue
                stream, frame = job
                size = input_size(frame.width, frame.height)
                if size not in warm:
                    self._warm(backend, size, warm)
                if stream.size != size:
                    stream.size, stream.state = size, None
                t0 = time.perf_counter()
                rgb = frame_to_rgb(frame, size)
                gain = lift_gain(rgb)          # smoothed: single flashes must not make the mask jump
                stream.gain = stream.gain * 0.9 + gain * 0.1 if stream.gain else gain
                mask, state = backend.run(brighten(rgb, stream.gain), stream.state)
                now = time.perf_counter()
                result = MatteResult(frame, FrameData(GRAY, mask.shape[1], mask.shape[0], [mask], [mask.shape[1]],
                                                      serial=next_serial()), now)
                with self._lock:
                    stream.state, stream.result = state, result
                    stream.waiting_since = now if stream.pending is not None else 0.0
                self.runs += 1
                failures = 0
                self._set_state(RUNNING)
                count += 1
                busy += now - t0
                if now - t_count >= STATS_S:
                    self.rate, self.run_ms = count / (now - t_count), 1000 * busy / count
                    count, t_count, busy = 0, now, 0.0
                    self.events.changed.emit()
            except Exception as exc:  # noqa: BLE001 - a failing model must never stop the show
                backend = None
                missing = isinstance(exc, ModelMissing)
                if not missing and failures == 0:
                    log.exception("Person matting failed")
                self._set_state(NO_MODEL if missing else ERROR, str(exc).splitlines()[0][:200] if str(exc) else
                                type(exc).__name__)
                with self._lock:
                    for s in self._streams.values():
                        s.result = s.state = None
                self._pause(RETRY_DELAYS[min(failures, len(RETRY_DELAYS) - 1)])
                failures += 1
        backend = None
        self.state, self.detail, self.rate = IDLE, "", 0.0
        with self._lock:
            self._streams.clear()

    def _warm(self, backend, size: tuple[int, int], warm: set) -> None:
        """First run for an input size (compiles the DirectML shaders); its duration is no hang."""
        self._set_state(WARMUP)
        t0 = time.perf_counter()
        state = None
        for _ in range(2):                  # the second run has recurrent state inputs of full size
            _, state = backend.run(np.zeros((size[1], size[0], 3), np.uint8), state)
        warm.add(size)
        with self._lock:                    # what waited during the warm-up starts counting now
            now = time.perf_counter()
            for s in self._streams.values():
                s.waiting_since = now if s.waiting_since else 0.0
        log.info("Person matting ready for %dx%d on %s after %.1f s", *size, self.device or "?",
                 time.perf_counter() - t0)


MATTING = MattingService()
