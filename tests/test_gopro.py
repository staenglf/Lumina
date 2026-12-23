"""GoPro (WLAN) input against a fake camera (HTTP API + FFmpeg UDP stream on localhost)."""

import socket
import time

import pytest
from conftest import pump
from fake_gopro import FakeGoPro, find_ffmpeg

from lumina.inputs.gopro import CONNECTING, LIVE, LOST, GoProCapture, parse_device

needs_ffmpeg = pytest.mark.skipif(find_ffmpeg() is None, reason="ffmpeg.exe not found")


def _free_udp_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait(app, cond, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def test_parse_device():
    assert parse_device("") == ("10.5.5.9", 8080, 8554)
    assert parse_device("10.5.5.9") == ("10.5.5.9", 8080, 8554)
    assert parse_device("127.0.0.1:1234:5678") == ("127.0.0.1", 1234, 5678)


def test_missing_camera_never_blocks(qapp):
    """No camera: start returns at once, the status says why, stop is quick."""
    dead_api = _free_udp_port()           # nothing listens there
    cap = GoProCapture("gopro:test", f"127.0.0.1:{dead_api}:{_free_udp_port()}")
    t0 = time.perf_counter()
    cap.start()
    assert time.perf_counter() - t0 < 0.1
    assert _wait(qapp, lambda: cap.detail == "camera not reachable", 3)
    assert cap.state == CONNECTING and cap.latest() is None and "connecting" in cap.status_text()
    t0 = time.perf_counter()
    cap.stop()
    assert time.perf_counter() - t0 < 4.0


@needs_ffmpeg
def test_stream_start_status_reconnect_and_stop(qapp):
    port = _free_udp_port()
    fake = FakeGoPro(port, battery=64)
    cap = GoProCapture("gopro:test", fake.device)
    try:
        t0 = time.perf_counter()
        cap.start()
        assert _wait(qapp, lambda: cap.state == LIVE and cap.latest() is not None, 8), cap.status_text()
        first = time.perf_counter() - t0
        assert first < 4.0
        frame = cap.latest()
        assert (frame.width, frame.height) == (1280, 720)
        assert fake.streaming and "/gopro/camera/stream/start" in fake.requests
        assert _wait(qapp, lambda: fake.keep_alives >= 1, 5)
        assert cap.battery == 64 and "battery 64 %" in cap.status_text()
        # frames keep coming and the decoder does not fall behind
        n0 = cap.frames_received
        assert _wait(qapp, lambda: cap.frames_received >= n0 + 20, 3)
        assert cap.latency_hint < 0.35
        # camera stops sending -> signal lost, comes back -> live again (automatic reconnect)
        fake.paused = True
        fake.stop_stream()
        assert _wait(qapp, lambda: cap.state == LOST, 5), cap.status_text()
        assert "signal lost" in cap.status_text()
        fake.paused = False
        assert _wait(qapp, lambda: cap.state == LIVE, 12), cap.status_text()
    finally:
        t0 = time.perf_counter()
        cap.stop()
        stop_time = time.perf_counter() - t0
        fake_streaming = fake.streaming
        fake.shutdown()
    assert stop_time < 4.0
    assert not fake_streaming and "/gopro/camera/stream/stop" in fake.requests
    assert _port_free(port), "UDP port still in use after stop"


@needs_ffmpeg
def test_gopro_clip_runs_through_effects(services):
    """A GoPro clip behaves like a webcam clip: shared capture, own effect chain per clip."""
    from lumina.clips.clip import Clip
    from lumina.inputs.live import HUB
    from lumina.media.item import GOPRO
    fake = FakeGoPro(_free_udp_port())
    s = services.session
    item = s.media.add_live(GOPRO, fake.device, "GoPro (WLAN)")
    l1 = s.layers.add_layer()
    l2 = s.layers.add_layer()
    try:
        l1.set_clip(0, Clip(item.uid))
        l2.set_clip(0, Clip(item.uid))
        l2.clip_at(0).add_effect("invert")
        l2.set("opacity", 0.0)
        l1.trigger(0, transition=False)
        l2.trigger(0, transition=False)
        key = f"{GOPRO}:{fake.device}"
        assert HUB.running().get(key) == 2          # one stream, two clips
        assert _wait(services.app, lambda: HUB.capture(key).state == LIVE, 8)
        pump(services, 0.5)
        plain = services.engine.read_texture("composition").astype(int)
        assert plain[..., :3].mean() > 10, "composition is black"
        l1.set("opacity", 0.0)
        l2.set("opacity", 1.0)
        pump(services, 0.3)
        inverted = services.engine.read_texture("composition").astype(int)
        assert abs(inverted[..., :3].mean() - (255 - plain[..., :3].mean())) < 40
        # leaving the clips stops the stream on the camera
        l1.clear(transition=False)
        l2.clear(transition=False)
        pump(services, 0.3)
        assert key not in HUB.running()
        assert _wait(services.app, lambda: not fake.streaming, 6)
    finally:
        s.set_modified(False)
        for layer in (l1, l2):
            s.layers.remove(layer.uid)
        s.media.remove(item.uid)
        fake.shutdown()


def test_input_menu_lists_gopro(qapp):
    from PySide6.QtWidgets import QMenu
    from lumina.media.library import MediaLibrary
    from lumina.ui.library_panel import fill_live_input_menu
    lib = MediaLibrary()
    menu = QMenu()
    chosen = []
    fill_live_input_menu(menu, lib, chosen.append)
    action = next(a for a in menu.actions() if a.text().strip() == "GoPro (WLAN)")
    action.trigger()
    assert chosen and chosen[0].kind == "gopro" and chosen[0].device == "10.5.5.9"


def test_gopro_item_saved_with_project(qapp):
    from lumina.media.library import MediaLibrary
    lib = MediaLibrary()
    item = lib.add_live("gopro", "10.5.5.9", "GoPro (WLAN)")
    restored = MediaLibrary()
    restored.load_list(lib.to_list())
    back = restored.get(item.uid)
    assert back.kind == "gopro" and back.device == "10.5.5.9" and back.is_live
    assert back.describe().startswith("GoPro (WLAN)")
