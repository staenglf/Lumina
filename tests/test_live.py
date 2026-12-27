"""Live inputs: webcam shared between layers, NDI send -> receive loopback (skipped without hardware/runtime)."""

import time

import pytest
from conftest import pump

from lumina.clips.clip import Clip


def _wait(services, cond, timeout):
    end = time.time() + timeout
    while time.time() < end and not cond():
        pump(services, 0.05)
    return cond()


def test_webcam_shared_by_two_layers(services):
    from lumina.inputs.camera import list_cameras
    from lumina.inputs.live import HUB
    cams = list_cameras()
    if not cams:
        pytest.skip("no camera")
    s = services.session
    item = s.media.add_live("camera", cams[0].device, cams[0].name)
    l1, l2 = s.layers.add_layer(), s.layers.add_layer()
    for layer in (l1, l2):
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
    l2.clip_at(0).add_effect("edge")
    key = f"camera:{cams[0].device}"
    assert _wait(services, lambda: HUB.capture(key) is not None and HUB.capture(key).latest() is not None, 8)
    cap = HUB.capture(key)
    assert HUB._refs[key] == 2                              # opened once, used twice
    pump(services, 0.3)
    a = services.engine.read_texture(f"clip:{l1.clip_at(0).uid}")
    b = services.engine.read_texture(f"clip:{l2.clip_at(0).uid}")
    assert a is not None and b is not None and abs(float(a.mean()) - float(b.mean())) > 1
    assert cap.error is None
    s.layers.remove(l1.uid)
    s.layers.remove(l2.uid)
    pump(services, 0.2)
    assert key not in HUB.running()                         # released with the last user


def test_ndi_loopback(services, testmedia):
    from lumina.inputs.live import HUB
    from lumina.ndi.lib import NDILib
    from lumina.ndi.receiver import NDIFinder
    if NDILib.get() is None:
        pytest.skip("NDI runtime not installed")
    s = services.session
    s.mapping.set_enabled(False)
    [img] = s.media.import_files([testmedia / "pattern.jpg"])
    src_layer = s.layers.add_layer(img.uid)
    cfg = s.ndi.add()
    s.ndi.update(cfg.uid, name="Lumina Test Loopback", width=320, height=180, fps=30.0, enabled=True)
    finder = NDIFinder.instance()
    assert finder.start()
    assert _wait(services, lambda: any("Lumina Test Loopback" in n for n in finder.sources()), 10)
    name = next(n for n in finder.sources() if "Lumina Test Loopback" in n)
    item = s.media.add_live("ndi", name, name)
    rx = s.layers.add_layer()
    rx.set_clip(0, Clip(item.uid))
    rx.trigger(0, transition=False)
    key = f"ndi:{name}"
    assert _wait(services, lambda: HUB.capture(key) is not None and HUB.capture(key).frames_received > 10, 10)
    cap = HUB.capture(key)
    assert (cap.width, cap.height) == (320, 180)
    assert "receiver" in services.ndi.stats(cfg.uid)
    s.ndi.update(cfg.uid, enabled=False)
    s.ndi.remove(cfg.uid)
    s.layers.remove(rx.uid)
    s.layers.remove(src_layer.uid)


def test_ndi_colors_and_alpha(services):
    """Known colours sent over NDI arrive unchanged in the clip texture, the preview and the composition
    (regression: orange became cyan and transparent became green, the runtime's RGBA frames are scrambled)."""
    import numpy as np

    from lumina.inputs.live import HUB
    from lumina.media.frame_preview import frame_to_qimage
    from lumina.ndi.lib import NDILib
    from lumina.ndi.receiver import NDIFinder
    from lumina.ndi.sender import NdiSender
    lib = NDILib.get()
    if lib is None:
        pytest.skip("NDI runtime not installed")
    w, h = 1280, 720
    patches = {(160, 360): (255, 128, 0, 255), (480, 360): (255, 230, 200, 255),       # orange, cream
               (800, 360): (255, 128, 0, 128), (1120, 360): (0, 0, 0, 0)}              # half, transparent
    img = np.zeros((h, w, 4), np.uint8)
    for (x, _), (r, g, b, a) in patches.items():
        img[:, x - 160:x + 160] = (b, g, r, a)
    s = services.session
    s.mapping.set_enabled(False)
    sender = NdiSender(lib, "Lumina Test Colors", 30.0)
    layer = None
    try:
        def step(cond):
            sender.push(img, 0.0)
            return cond()
        finder = NDIFinder.instance()
        assert finder.start()
        assert _wait(services, lambda: step(lambda: any("Lumina Test Colors" in n for n in finder.sources())), 10)
        name = next(n for n in finder.sources() if "Lumina Test Colors" in n)
        item = s.media.add_live("ndi", name, name)
        layer = s.layers.add_layer()
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
        key = f"ndi:{name}"
        assert _wait(services, lambda: step(
            lambda: HUB.capture(key) is not None and HUB.capture(key).frames_received > 10), 10)
        pump(services, 0.3)

        clip = services.engine.read_texture(f"clip:{layer.clip_at(0).uid}")
        ch, cw = clip.shape[:2]
        for (x, y), want in patches.items():
            got = clip[y * ch // h, x * cw // w].astype(int)
            assert abs(got[3] - want[3]) <= 4, (want, got)
            if want[3]:
                assert np.abs(got[:3] - want[:3]).max() <= 6, (want, got)

        q = frame_to_qimage(HUB.capture(key).latest(), 160)
        for (x, y), want in patches.items():
            c = q.pixelColor(x * q.width() // w, y * q.height() // h)
            got = np.array([c.red(), c.green(), c.blue()])
            assert np.abs(got - want[:3]).max() <= 6, (want, got)

        comp = services.engine.read_texture("composition")
        hh, ww = comp.shape[:2]
        got = comp[hh // 2, ww * 160 // w].astype(int)
        assert np.abs(got[:3] - (255, 128, 0)).max() <= 6, got
    finally:
        if layer is not None:
            s.layers.remove(layer.uid)
        sender.close()


def _camera_capture(services):
    from lumina.inputs.camera import list_cameras
    from lumina.inputs.live import HUB
    cams = list_cameras()
    if not cams:
        pytest.skip("no camera")
    s = services.session
    item = s.media.add_live("camera", cams[0].device, cams[0].name)
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    key = f"camera:{cams[0].device}"
    assert _wait(services, lambda: HUB.capture(key) is not None and HUB.capture(key).state == "live", 10)
    return HUB.capture(key), layer


def test_camera_reconnects_after_failures(services, monkeypatch):
    import lumina.inputs.camera as camera
    monkeypatch.setattr(camera, "NO_FRAME_S", 1.0)
    cap, layer = _camera_capture(services)
    try:
        # 1) camera stops delivering frames (driver hang)
        camera.run_in_camera_thread(lambda: cap._camera.stop())
        assert _wait(services, lambda: cap.state == "signal lost", 4)
        assert cap.latest() is not None                     # clips keep the last frame meanwhile
        assert _wait(services, lambda: cap.state == "live", 12)
        assert cap.reconnects == 1
        # 2) error reported by the camera
        camera.run_in_camera_thread(lambda: cap._on_error("simulated device error"))
        assert _wait(services, lambda: cap.state == "signal lost", 2)
        assert _wait(services, lambda: cap.state == "live", 12)
        assert cap.reconnects == 2
        # 3) unplugged: device disappears from the list, comes back later
        real_find = cap._find_device
        monkeypatch.setattr(cap, "_find_device", lambda: None)
        camera.run_in_camera_thread(cap._on_devices_changed)
        assert _wait(services, lambda: cap.state == "signal lost" and cap._camera is None, 3)
        pump(services, 2.5)                                  # retries while it is gone
        assert cap.state == "signal lost" and "not connected" in cap.status_text()
        monkeypatch.setattr(cap, "_find_device", real_find)
        camera.run_in_camera_thread(cap._on_devices_changed)  # plugged in again
        assert _wait(services, lambda: cap.state == "live", 12)
        assert cap.reconnects == 3
        n = cap.frames_received
        pump(services, 0.5)
        assert cap.frames_received > n                       # frames flow again
    finally:
        services.session.layers.remove(layer.uid)
        pump(services, 0.2)


def test_missing_camera_retries_without_crash(services):
    from lumina.inputs.live import HUB
    s = services.session
    item = s.media.add_live("camera", "no-such-camera", "Ghost cam")
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    try:
        pump(services, 1.5)
        cap = HUB.capture("camera:no-such-camera")
        assert cap is not None and cap.state == "connecting" and cap._camera is None
        assert "not connected" in cap.status_text()
    finally:
        s.layers.remove(layer.uid)
        s.media.remove(item.uid)
        pump(services, 0.2)
