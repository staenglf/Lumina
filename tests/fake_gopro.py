"""A fake GoPro for tests: Open GoPro HTTP endpoints + an FFmpeg H.264/MPEG-TS stream over UDP.

The stream is sent to 127.0.0.1:<udp_port> while the camera is "streaming" (between stream/start and
stream/stop), like the real camera does. Needs ffmpeg.exe (PATH or the winget Gyan.FFmpeg package).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    pattern = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe")
    hits = glob.glob(pattern)
    return hits[0] if hits else None


class FakeGoPro:
    def __init__(self, udp_port: int, battery: int = 77, size: str = "1280x720", fps: int = 30):
        self.udp_port = udp_port
        self.battery = battery
        self.size, self.fps = size, fps
        self.streaming = False
        self.paused = False          # True: camera ignores stream/start (signal loss)
        self.keep_alives = 0
        self.requests: list[str] = []
        self.ffmpeg = find_ffmpeg()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                fake.requests.append(path)
                if path == "/gopro/camera/state":
                    body = {"status": {"32": int(fake.streaming), "33": 0, "70": fake.battery}, "settings": {}}
                elif path == "/gopro/camera/stream/start":
                    fake.start_stream()
                    body = {}
                elif path == "/gopro/camera/stream/stop":
                    fake.stop_stream()
                    body = {}
                elif path == "/gopro/camera/keep_alive":
                    fake.keep_alives += 1
                    body = {}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.api_port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def device(self) -> str:
        return f"127.0.0.1:{self.api_port}:{self.udp_port}"

    def start_stream(self) -> None:
        with self._lock:
            if self.paused or (self._proc is not None and self._proc.poll() is None):
                return
            self.streaming = True
            # a moving test pattern with a running clock; key frame every second like the camera
            self._proc = subprocess.Popen(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi",
                 "-i", f"testsrc2=size={self.size}:rate={self.fps}", "-c:v", "libx264", "-preset", "ultrafast",
                 "-tune", "zerolatency", "-g", str(self.fps), "-f", "mpegts",
                 f"udp://127.0.0.1:{self.udp_port}?pkt_size=1316"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def stop_stream(self) -> None:
        with self._lock:
            self.streaming = False
            if self._proc is not None:
                self._proc.kill()
                self._proc.wait(5)
                self._proc = None

    def shutdown(self) -> None:
        self.stop_stream()
        self.server.shutdown()
        self.server.server_close()
