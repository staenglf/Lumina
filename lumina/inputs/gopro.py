"""GoPro over WLAN (Open GoPro HTTP API + H.264/MPEG-TS preview stream over UDP).

Tested against the HERO9 Black (firmware HD9.01.01.72). The PC joins the camera's WLAN, the camera is
at 10.5.5.9:8080 and sends its preview stream to UDP port 8554 of the client that started it.

The capture plugs into the LiveHub like a webcam: one capture per camera no matter how many clips use
it, every clip runs its own effects on the frames. Everything that touches the network runs on two
background threads with short timeouts, so a missing camera never blocks the UI:

* control thread: keep-alive every 3 s, camera state (stream flag, battery) every ~10 s
* stream thread: starts the stream, receives + decodes it with PyAV, reconnects with back-off

Latency: FFmpeg buffering is disabled (nobuffer / low_delay, small probe, slice threading) and only
the newest decoded frame is published; the renderer always takes the latest one. If decoding still
falls behind (lag measured from the stream timestamps) non-key frames are skipped until it caught up,
so the delay cannot grow.

device string: "10.5.5.9" or "host:api_port:udp_port" (tests use a local fake camera).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request

from PySide6.QtCore import QObject, Signal

from lumina.inputs.live import HUB, SharedCapture
from lumina.playback.frames import frame_from_av

log = logging.getLogger(__name__)

GOPRO = "gopro"
DEFAULT_DEVICE = "10.5.5.9"
DISPLAY_NAME = "GoPro (WLAN)"
API_PORT = 8080
STREAM_PORT = 8554

CONNECTING, LIVE, LOST, STOPPED = "connecting", "live", "signal lost", "stopped"

KEEP_ALIVE_S = 3.0
STATE_POLL_S = 10.0
HTTP_TIMEOUT_S = 1.5
OPEN_TIMEOUT_S = 5.0          # no stream data within this time -> retry
READ_TIMEOUT_S = 2.0          # stream silent for this long -> signal lost
MAX_LAG_S = 0.35              # decode behind the stream by more -> drop non-key frames
RETRY_DELAYS = (1.0, 2.0, 3.0, 5.0)


def parse_device(device: str) -> tuple[str, int, int]:
    parts = (device or DEFAULT_DEVICE).split(":")
    host = parts[0] or DEFAULT_DEVICE
    api = int(parts[1]) if len(parts) > 1 and parts[1] else API_PORT
    udp = int(parts[2]) if len(parts) > 2 and parts[2] else STREAM_PORT
    return host, api, udp


class GoProEvents(QObject):
    """Status changes of GoPro captures (emitted from worker threads, delivered queued to the UI)."""
    changed = Signal(str)        # capture key


EVENTS = GoProEvents()


class GoProCapture(SharedCapture):
    def __init__(self, key: str, device: str):
        super().__init__(key)
        self.device = device
        self.host, self.api_port, self.udp_port = parse_device(device)
        self.state = CONNECTING
        self.battery: int | None = None
        self.detail = ""
        self.last_frame_time = 0.0
        self.latency_hint = 0.0          # current measured decode lag (s)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._container = None

    # --- public -----------------------------------------------------------
    def status_text(self) -> str:
        text = {CONNECTING: "connecting…", LIVE: "live", LOST: "signal lost – reconnecting",
                STOPPED: "stopped"}[self.state]
        if self.state == LIVE and self.width:
            text += f" · {self.width}×{self.height}" + (f" · {self.fps:.0f} fps" if self.fps >= 1 else "")
        elif self.detail and self.state != LIVE:
            text += f" ({self.detail})"
        if self.battery is not None:
            text += f" · battery {self.battery} %"
        return text

    def status_short(self) -> str:
        """Compact form for small tiles: state and battery."""
        text = {CONNECTING: "connecting…", LIVE: "live", LOST: "signal lost", STOPPED: "stopped"}[self.state]
        return text + (f" · {self.battery} %" if self.battery is not None else "")

    def start(self) -> None:
        self._stop.clear()
        for target, name in ((self._control_loop, "control"), (self._stream_loop, "stream")):
            t = threading.Thread(target=target, name=f"gopro-{name}:{self.host}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        """Stops the stream on the camera and frees the UDP port (returns within ~3 s even if the camera
        is gone)."""
        self._stop.set()
        for t in self._threads:
            t.join(READ_TIMEOUT_S + 1.0)
        self._threads.clear()
        self._http("/gopro/camera/stream/stop")
        self._set_state(STOPPED)

    # --- helpers ----------------------------------------------------------
    def _http(self, path: str, timeout: float = HTTP_TIMEOUT_S) -> tuple[int | None, str]:
        url = f"http://{self.host}:{self.api_port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                return r.status, r.read().decode(errors="replace")
        except Exception as exc:  # noqa: BLE001  (no camera, timeout, HTTP error)
            return None, str(exc)

    def _set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) == (self.state, self.detail):
            return
        if state != self.state:
            log.info("GoPro %s: %s%s", self.host, state, f" ({detail})" if detail else "")
        self.state, self.detail = state, detail
        self.error = None if state in (LIVE, STOPPED) else (detail or state)
        EVENTS.changed.emit(self.key)

    def _poll_state(self) -> bool:
        code, body = self._http("/gopro/camera/state")
        if code != 200:
            return False
        try:
            status = json.loads(body).get("status", {})
            battery = status.get("70")
            battery = int(battery) if battery is not None else None
        except (ValueError, TypeError, AttributeError):
            return True
        if battery != self.battery:
            self.battery = battery
            EVENTS.changed.emit(self.key)
        return True

    # --- threads ------------------------------------------------------------
    def _control_loop(self) -> None:
        next_poll = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_poll:
                self._poll_state()
                next_poll = now + STATE_POLL_S
            else:
                self._http("/gopro/camera/keep_alive")
            self._stop.wait(KEEP_ALIVE_S)

    def _stream_loop(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            if not self._poll_state():
                self._set_state(LOST if self.frames_received else CONNECTING, "camera not reachable")
                self._stop.wait(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                attempt += 1
                continue
            self._set_state(LOST if self.frames_received else CONNECTING,
                            "waiting for video" if attempt == 0 else "restarting stream")
            got_frames = False
            try:
                got_frames = self._receive()
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)
                if "10048" in msg or "address already in use" in msg.lower():
                    msg = f"UDP port {self.udp_port} is used by another program"
                elif "timed out" in msg.lower() or "immediate exit" in msg.lower() or "Errno 5" in msg:
                    # never received anything: most likely blocked on the way (see README)
                    msg = f"no video on UDP {self.udp_port}" + ("" if self.frames_received else " (firewall / VPN?)")
                if not self._stop.is_set():
                    self._set_state(LOST if self.frames_received else CONNECTING, msg)
                    log.debug("GoPro stream error: %s", exc)
            attempt = 0 if got_frames else attempt + 1
            if not self._stop.is_set():
                self._stop.wait(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)] if not got_frames else 0.3)

    def _receive(self) -> bool:
        import av

        # Start (or restart) the stream; HERO9 firmwares that ignore the Open GoPro call accept the legacy one.
        code, _ = self._http("/gopro/camera/stream/start")
        if code != 200:
            self._http("/gp/gpControl/execute?p1=gpStream&c1=restart")
        url = (f"udp://0.0.0.0:{self.udp_port}?overrun_nonfatal=1&fifo_size=200000"
               f"&buffer_size=1048576&timeout={int(READ_TIMEOUT_S * 1e6)}")
        opts = {"fflags": "nobuffer+discardcorrupt", "flags": "low_delay", "probesize": "300000",
                "analyzeduration": "300000", "max_delay": "0"}
        container = av.open(url, options=opts, timeout=(OPEN_TIMEOUT_S, READ_TIMEOUT_S))
        self._container = container
        got = False
        try:
            vs = container.streams.video[0]
            cc = vs.codec_context
            cc.thread_type = "SLICE"          # frame threading would add one frame of delay per thread
            tb = float(vs.time_base) if vs.time_base else 1 / 90000
            offset = None                      # wall clock - stream clock (minimum seen = no lag)
            skipping = False
            t_count, n = time.perf_counter(), 0
            for packet in container.demux(vs):
                if self._stop.is_set() or packet.size == 0:
                    break                      # end of stream: buffered frames would only be stale
                for frame in packet.decode():
                    now = time.perf_counter()
                    if frame.pts is not None:
                        diff = now - frame.pts * tb
                        offset = diff if offset is None else min(offset, diff)
                        self.latency_hint = diff - offset
                        if self.latency_hint > MAX_LAG_S and not skipping:
                            skipping = True
                            cc.skip_frame = "NONKEY"
                            log.info("GoPro: decoder %.2f s behind, dropping frames to catch up", self.latency_hint)
                        elif skipping and self.latency_hint < 0.08:
                            skipping = False
                            cc.skip_frame = "DEFAULT"
                    self.publish(frame_from_av(frame, now))
                    self.last_frame_time = now
                    n += 1
                    if not got:
                        got = True
                        self._set_state(LIVE)
                    if now - t_count >= 1.0:
                        self.fps, n, t_count = n / (now - t_count), 0, now
                        EVENTS.changed.emit(self.key)
        finally:
            self._container = None
            container.close()
        return got


HUB.register_kind(GOPRO, GoProCapture)
