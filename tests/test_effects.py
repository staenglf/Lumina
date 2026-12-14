"""Effects: every registered effect compiles and renders; behaviour checks for the stateful ones."""

import numpy as np
import pytest
from conftest import pump

from lumina.clips.clip import Clip
from lumina.effects.base import all_effects, get_effect
from lumina.effects.builtin_more import _strobe_prepare, strobe_rate_hz


@pytest.fixture()
def gradient_clip(services, tmp_path):
    """A layer with a launched clip showing a colour gradient (320x180 composition)."""
    from PySide6.QtGui import QImage
    s = services.session
    s.mapping.set_enabled(False)
    s.set_composition_size(320, 180)
    h, w = 180, 320
    x = np.linspace(0, 255, w, dtype=np.float32)
    y = np.linspace(0, 255, h, dtype=np.float32)
    arr = np.zeros((h, w, 4), np.uint8)
    arr[..., 0] = x[None, :]
    arr[..., 1] = y[:, None]
    arr[..., 2] = 255 - x[None, :]
    arr[..., 3] = 255
    path = tmp_path / "grad.png"
    QImage(arr.data, w, h, w * 4, QImage.Format.Format_RGBA8888).save(str(path))
    [item] = s.media.import_files([path])
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    pump(services, 0.2)
    yield layer.clip_at(0), layer
    s.layers.remove(layer.uid)
    s.set_composition_size(1920, 1080)


def _clip_px(services, clip):
    return services.engine.read_texture(f"clip:{clip.uid}")


def test_all_effects_compile_and_render(services, gradient_clip):
    clip, layer = gradient_clip
    base = _clip_px(services, clip).astype(int)
    ids = sorted(d.id for d in all_effects())
    assert len(ids) >= 45
    unchanged = []
    for eid in ids:
        assert services.engine.compile_effect(get_effect(eid)) is not None, eid
        inst = clip.add_effect(eid)
        pump(services, 0.05)
        out = _clip_px(services, clip)
        assert out is not None and out.shape == base.shape, eid
        if np.abs(out.astype(int) - base).max() < 3:
            unchanged.append(eid)
        clip.remove_effect(inst.uid)
    # defaults that are intentionally neutral (identity at default values)
    neutral = {"brightness", "contrast", "saturation", "hue", "gamma", "rgb_adjust", "blur", "levels",
               "exposure", "lut", "mask_crop", "transform_fx", "sharpen", "delay_rgb", "trails",
               "strobe", "chroma_key", "mirror", "slide", "twisted",
               "auto_mask"}  # gradient has no dark areas
    assert not (set(unchanged) - neutral), set(unchanged) - neutral


def test_chroma_key_and_mask(services, gradient_clip):
    clip, _ = gradient_clip
    inst = clip.add_effect("mask_crop")
    clip.set_effect_value(inst.uid, "left", 0.5)
    pump(services, 0.05)
    out = _clip_px(services, clip)
    assert out[90, 40, 3] < 5 and out[90, 280, 3] > 250            # left half transparent
    clip.remove_effect(inst.uid)
    key = clip.add_effect("chroma_key")
    clip.set_effect_value(key.uid, "color", (0.0, 0.0, 1.0))         # key out blue (left side)
    clip.set_effect_value(key.uid, "tolerance", 0.3)
    pump(services, 0.05)
    out = _clip_px(services, clip)
    assert out[5, 2, 3] < 30 and out[5, 317, 3] > 200
    clip.remove_effect(key.uid)


def test_lut_identity_and_invert(services, gradient_clip, tmp_path):
    clip, _ = gradient_clip
    n = 9
    lines_id, lines_inv = ["LUT_3D_SIZE 9"], ["LUT_3D_SIZE 9"]
    for b in range(n):
        for g in range(n):
            for r in range(n):
                v = (r / (n - 1), g / (n - 1), b / (n - 1))
                lines_id.append("%f %f %f" % v)
                lines_inv.append("%f %f %f" % tuple(1 - c for c in v))
    (tmp_path / "id.cube").write_text("\n".join(lines_id))
    (tmp_path / "inv.cube").write_text("\n".join(lines_inv))
    base = _clip_px(services, clip).astype(int)
    inst = clip.add_effect("lut")
    clip.set_effect_value(inst.uid, "lut", str(tmp_path / "id.cube"))
    pump(services, 0.05)
    assert np.abs(_clip_px(services, clip).astype(int) - base)[..., :3].max() <= 3
    clip.set_effect_value(inst.uid, "lut", str(tmp_path / "inv.cube"))
    pump(services, 0.05)
    out = _clip_px(services, clip).astype(int)
    assert np.abs(out[..., :3] - (255 - base[..., :3])).max() <= 3
    clip.remove_effect(inst.uid)


def test_strobe_safety_limit():
    values = {"sync": 1, "rate": 12.0, "duty": 0.5, "division": 3}
    assert strobe_rate_hz(values, 120) == 12.0
    # with a 3 Hz limit the on/off pattern must never toggle faster than 3 Hz
    states = [_strobe_prepare(values, {"t": i / 600.0, "beat": 0.0, "bpm": 120, "strobe_limit_hz": 3.0})["u_flash"]
              for i in range(600)]
    toggles = sum(1 for a, b in zip(states, states[1:]) if a != b)
    assert toggles <= 6 + 1                                   # 3 cycles per second -> 6 edges
    # BPM sync: 1/4 at 120 BPM = 2 Hz, on for the first half of each beat
    v2 = {"sync": 0, "division": 2, "duty": 0.5}
    assert strobe_rate_hz(v2, 120) == pytest.approx(2.0)
    assert _strobe_prepare(v2, {"t": 0, "beat": 10.2, "bpm": 120, "strobe_limit_hz": 3})["u_flash"] == 1.0
    assert _strobe_prepare(v2, {"t": 0, "beat": 10.7, "bpm": 120, "strobe_limit_hz": 3})["u_flash"] == 0.0


def test_trails_and_delay_keep_state(services, gradient_clip):
    clip, _ = gradient_clip
    tr = clip.add_effect("trails")
    dl = clip.add_effect("delay_rgb")
    pump(services, 0.3)
    gpu = services.engine._clips[clip.uid]
    assert tr.uid in gpu.fx and gpu.fx[tr.uid].feedback is not None
    assert dl.uid in gpu.fx and len(gpu.fx[dl.uid].ring) == get_effect("delay_rgb").history
    clip.remove_effect(tr.uid)
    clip.remove_effect(dl.uid)
    pump(services, 0.05)
    assert not gpu.fx                                          # state released with the effect
