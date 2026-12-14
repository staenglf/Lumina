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
