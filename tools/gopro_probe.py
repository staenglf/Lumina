"""GoPro WLAN stream probe (standalone, no Lumina code involved).

Checks step by step where the preview stream gets lost and writes everything to
tools/gopro_probe.log:

  1. network: local IPs, is there an address in 10.5.5.x, can 10.5.5.9:8080 be reached
  2. camera state: /gopro/camera/state -> 32 (stream), 33 (SD), 70 (battery)
  3. raw UDP: binds 0.0.0.0:8554 BEFORE starting the stream, sends keep-alive every 3 s
     and counts datagrams / bytes / sender addresses / MPEG-TS sync bytes (0x47)
  4. if no packets arrive: retries with the legacy HERO9 command gpStream restart
  5. decode: opens udp://0.0.0.0:8554 with PyAV (low-latency flags), measures fps and size
  6. stops the stream again

Usage (in the GoPro WLAN):  .venv\\Scripts\\python.exe tools\\gopro_probe.py [seconds]
Nothing on the PC is changed (no firewall or network settings).
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOST = "10.5.5.9"
API = f"http://{HOST}:8080"
PORT = 8554
LOG = Path(__file__).with_suffix(".log")
_lines: list[str] = []


def log(msg: str = "") -> None:
    line = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(line, flush=True)
    _lines.append(line)


def http(path: str, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(API + path, timeout=timeout) as r:
            body = r.read().decode(errors="replace")
            return r.status, body
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def local_ips() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:  # the address Windows would use to reach the camera
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((HOST, PORT))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips)


def route_ip() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((HOST, PORT))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def state() -> dict | None:
    code, body = http("/gopro/camera/state")
    if code != 200:
        log(f"   state: {body}")
        return None
    try:
        st = json.loads(body).get("status", {})
    except ValueError:
        return None
    return {k: st.get(k) for k in ("32", "33", "70")}


class KeepAlive(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop_event = threading.Event()

    def run(self):
        while not self.stop_event.wait(3.0):
            http("/gopro/camera/keep_alive", 1.5)


def udp_count(seconds: float, sock: socket.socket) -> dict:
    stats = {"packets": 0, "bytes": 0, "senders": set(), "ts_sync": 0, "first_after": None}
    t0 = time.perf_counter()
    sock.settimeout(0.5)
    while time.perf_counter() - t0 < seconds:
        try:
            data, addr = sock.recvfrom(65536)
        except socket.timeout:
            continue
        except OSError as exc:
            log(f"   recv error: {exc}")
            break
        if stats["first_after"] is None:
            stats["first_after"] = time.perf_counter() - t0
        stats["packets"] += 1
        stats["bytes"] += len(data)
        stats["senders"].add(f"{addr[0]}:{addr[1]}")
        if data[:1] == b"\x47":
            stats["ts_sync"] += 1
    return stats


def report_udp(stats: dict) -> None:
    log(f"   packets {stats['packets']}, {stats['bytes'] / 1024:.0f} KB, senders {sorted(stats['senders']) or '-'}, "
        f"TS sync 0x47 in {stats['ts_sync']} packets"
        + (f", first after {stats['first_after']:.2f} s" if stats["first_after"] is not None else ""))


def decode_test(seconds: float) -> None:
    try:
        import av
    except ImportError:
        log("   PyAV missing (run with .venv\\Scripts\\python.exe)")
        return
    url = f"udp://0.0.0.0:{PORT}?overrun_nonfatal=1&fifo_size=500000&timeout=3000000"
    opts = {"fflags": "nobuffer", "flags": "low_delay", "probesize": "500000", "analyzeduration": "500000"}
    t0 = time.perf_counter()
    try:
        with av.open(url, options=opts, timeout=(5.0, 3.0)) as c:
            vs = c.streams.video[0]
            vs.codec_context.flags |= av.codec.context.Flags.low_delay if hasattr(av.codec.context, "Flags") else 0
            log(f"   opened after {time.perf_counter() - t0:.2f} s: {vs.codec_context.name} "
                f"{vs.codec_context.width}x{vs.codec_context.height}")
            n, t1 = 0, time.perf_counter()
            for frame in c.decode(vs):
                n += 1
                if time.perf_counter() - t1 > seconds:
                    break
            dt = time.perf_counter() - t1
            log(f"   decoded {n} frames in {dt:.1f} s = {n / max(dt, 1e-3):.1f} fps, last {frame.width}x{frame.height}")
    except Exception as exc:  # noqa: BLE001
        log(f"   decode failed: {type(exc).__name__}: {exc}")


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0
    log("GoPro stream probe")
    log("1) network")
    ips = local_ips()
    rip = route_ip()
    log(f"   local IPv4: {ips}")
    log(f"   address used to reach {HOST}: {rip}")
    if not rip or not rip.startswith("10.5.5."):
        log("   !! no address in 10.5.5.x: the PC is not in the GoPro WLAN (or a VPN takes the route)")
    code, body = http("/gopro/camera/state")
    if code != 200:
        log(f"   !! camera API not reachable: {body}")
        return finish(2)
    log("   camera API reachable")

    log("2) camera state before start")
    log(f"   {state()}  (32 = stream active, 33 = SD status, 70 = battery %)")

    log(f"3) raw UDP on 0.0.0.0:{PORT}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    try:
        sock.bind(("0.0.0.0", PORT))
    except OSError as exc:
        log(f"   !! cannot bind UDP {PORT}: {exc} (another program uses the port, e.g. ffplay/Lumina)")
        return finish(3)
    keep = KeepAlive()
    keep.start()
    log(f"   stream/start -> {http('/gopro/camera/stream/start')}")
    stats = udp_count(seconds, sock)
    report_udp(stats)
    log(f"   state while streaming: {state()}")

    if stats["packets"] == 0:
        log("4) no packets: legacy HERO9 command gpStream restart")
        log(f"   -> {http('/gp/gpControl/execute?p1=gpStream&c1=restart')}")
        stats = udp_count(seconds, sock)
        report_udp(stats)
    sock.close()

    if stats["packets"]:
        log(f"5) decode with PyAV ({seconds:.0f} s)")
        decode_test(seconds)
    else:
        log("5) decode skipped: no UDP packets reached this program")
        log("   -> packets are dropped before the socket: firewall (Windows / Avira), VPN, wrong adapter,")
        log("      or the camera sends to another address. Check the sender/route lines above.")

    log("6) stop")
    keep.stop_event.set()
    log(f"   stream/stop -> {http('/gopro/camera/stream/stop')}")
    return finish(0 if stats["packets"] else 1)


def finish(code: int) -> int:
    LOG.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"log written to {LOG}")
    return code


if __name__ == "__main__":
    sys.exit(main())
