"""OSC input/output (python-osc, UDP).

Built-in addresses (layers and columns are numbered from 1; layer 1 = bottom layer):

    /lumina/layer/<n>/opacity <0..1>      /lumina/layer/<n>/volume <0..1>
    /lumina/layer/<n>/visible <0|1>       /lumina/layer/<n>/muted <0|1>
    /lumina/layer/<n>/playing <0|1>       /lumina/layer/<n>/blend <index>
    /lumina/layer/<n>/clear               /lumina/layer/<n>/clip/<c>/launch
    /lumina/column/<c>/launch             /lumina/clear
    /lumina/crossfader <0..1>             /lumina/crossfader/enabled <0|1>
    /lumina/bpm <bpm>                     /lumina/tap        /lumina/resync
    /lumina/transition/duration <s>
    /lumina/param <address> <0..1>        any parameter by internal address (control/targets.py)
    /lumina/trigger <address>             any action by internal address

Any other address can be mapped freely (OSC Learn). Float arguments are
expected normalized (0..1) unless noted. Output (if enabled) sends
/lumina/beat <int>, /lumina/bpm, /lumina/crossfader, /lumina/layer/<n>/opacity and
/lumina/layer/<n>/column (active clip column, 0 = none) whenever they change.
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QTimer

from lumina.control.manager import OSC
from lumina.control.targets import resolve

log = logging.getLogger(__name__)


class OscBridge:
    def __init__(self, manager, post):
        self.manager = manager
        self.session = manager.session
        self.post = post
        self._server = None
        self._thread = None
        self._client = None
        self._port = None
        self._out = None
        self.error = ""
        self.received = 0
        self.sent = 0
        self._state: dict[str, object] = {}
        self._timer = QTimer()
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._send_feedback)

    # --- configuration -------------------------------------------------------------
    def configure(self, model) -> None:
        want_port = int(model.osc_in_port) if model.osc_enabled else None
        if want_port != self._port:
            self._stop_server()
            if want_port is not None:
                self._start_server(want_port)
        out = (model.osc_out_host, int(model.osc_out_port)) if model.osc_out_enabled else None
        if out != self._out:
            self._out = out
            self._client = None
            if out is not None:
                try:
                    from pythonosc.udp_client import SimpleUDPClient
                    self._client = SimpleUDPClient(out[0], out[1])
                    self._state.clear()
                    self._timer.start()
                except Exception as exc:  # noqa: BLE001
                    self.error = f"OSC out: {exc}"
            if self._client is None:
                self._timer.stop()

    def _start_server(self, port: int) -> None:
        try:
            from pythonosc.dispatcher import Dispatcher
            from pythonosc.osc_server import BlockingOSCUDPServer
        except ImportError as exc:
            self.error = f"python-osc missing: {exc}"
            return
        disp = Dispatcher()
        disp.set_default_handler(self._on_message)
        try:
            self._server = BlockingOSCUDPServer(("0.0.0.0", port), disp)
        except OSError as exc:
            self.error = f"OSC port {port}: {exc}"
            log.warning("OSC input could not listen on %d: %s", port, exc)
            return
        self._port = port
        self.error = ""
        self._thread = threading.Thread(target=self._server.serve_forever, name="osc-in", daemon=True)
        self._thread.start()
        log.info("OSC input listening on UDP %d", port)

    def _stop_server(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            if self._thread:
                self._thread.join(2.0)
        self._server = self._thread = None
        self._port = None

    def close(self) -> None:
        self._timer.stop()
        self._stop_server()
        self._client = None

    @property
    def listening_port(self):
        return self._port

    # --- input (server thread) ----------------------------------------------------
    def _on_message(self, address: str, *args) -> None:
        self.received += 1
        value = 1.0
        for a in args:
            if isinstance(a, bool):
                value = 1.0 if a else 0.0
                break
            if isinstance(a, (int, float)):
                value = float(a)
                break
        self.post(OSC, address, value, args)

    # --- built-in addresses (GUI thread) -------------------------------------------
    def handle_builtin(self, address: str, value: float, args: tuple) -> bool:
        if not address.startswith("/lumina/"):
            return False
        parts = address.strip("/").split("/")[1:]
        s = self.session
        deck = s.layers
        try:
            if parts[0] == "layer" and len(parts) >= 3:
                layer = deck.layers[int(parts[1]) - 1]
                prop = parts[2]
                if prop in ("opacity", "volume"):
                    layer.set(prop, max(0.0, min(1.0, value)))
                elif prop in ("visible", "muted", "playing"):
                    layer.set(prop, value > 0.5)
                elif prop == "blend":
                    from lumina.core.enums import BLEND_MODES
                    arg = args[0] if args else 0
                    layer.set("blend_mode", arg if isinstance(arg, str) else BLEND_MODES[int(arg) % len(BLEND_MODES)])
                elif prop == "clear" and value > 0:
                    layer.clear()
                elif prop == "clip" and len(parts) >= 5 and parts[4] == "launch" and value > 0:
                    layer.trigger(int(parts[3]) - 1)
                elif prop == "launch" and value > 0:
                    layer.trigger(int(value) - 1)
                else:
                    return False
            elif parts[0] == "column" and len(parts) >= 3 and parts[2] == "launch":
                if value > 0:
                    deck.launch_column(int(parts[1]) - 1)
            elif parts[0] == "crossfader":
                if len(parts) > 1 and parts[1] == "enabled":
                    s.crossfader.set("enabled", value > 0.5)
                else:
                    s.crossfader.set("position", max(0.0, min(1.0, value)))
            elif parts[0] == "bpm":
                s.clock.set_bpm(value)
            elif parts[0] == "tap":
                if value > 0:
                    s.clock.tap()
            elif parts[0] == "resync":
                if value > 0:
                    s.clock.resync()
            elif parts[0] == "clear":
                if value > 0:
                    deck.clear_all()
            elif parts[0] == "transition" and parts[-1] == "duration":
                deck.set_transition(duration=max(0.0, value))
            elif parts[0] in ("param", "trigger") and args and isinstance(args[0], str):
                target = resolve(s, args[0])
                if target is None:
                    return True
                if target.is_action or parts[0] == "trigger":
                    target.trigger()
                else:
                    v = float(args[1]) if len(args) > 1 and isinstance(args[1], (int, float)) else 1.0
                    target.set_normalized(v)
            else:
                return False
        except (IndexError, ValueError) as exc:
            log.debug("OSC %s ignored: %s", address, exc)
        return True

    # --- output --------------------------------------------------------------------
    def send(self, address: str, *values) -> None:
        if self._client is None:
            return
        try:
            self._client.send_message(address, list(values) if len(values) != 1 else values[0])
            self.sent += 1
        except OSError as exc:
            self.error = f"OSC out: {exc}"

    def _send_feedback(self) -> None:
        import time
        s = self.session
        state = {
            "/lumina/beat": int(s.clock.beat(time.perf_counter())),
            "/lumina/bpm": round(s.clock.bpm, 2),
            "/lumina/crossfader": round(s.crossfader.position, 4),
        }
        for i, layer in enumerate(s.layers.layers, 1):
            state[f"/lumina/layer/{i}/opacity"] = round(layer.opacity, 4)
            state[f"/lumina/layer/{i}/column"] = (layer.active_column + 1) if layer.active_column is not None else 0
        for addr, v in state.items():
            if self._state.get(addr) != v:
                self._state[addr] = v
                self.send(addr, v)
