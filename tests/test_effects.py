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
               "person_cutout",         # only acts on live inputs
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


# ----------------------------------------------------------------------------- RazziaCam extensions
def test_gradient_map_luma_and_rgb(services, gradient_clip):
    clip, _ = gradient_clip
    inst = clip.add_effect("gradient_map")
    for k, v in (("stops", 2), ("color1", (1.0, 0.0, 0.0)), ("color2", (1.0, 0.0, 0.0))):
        clip.set_effect_value(inst.uid, k, v)
    pump(services, 0.05)
    out = _clip_px(services, clip).astype(int)
    assert np.abs(out[..., 0] - 255).max() <= 1 and out[..., 1].max() <= 1 and out[..., 2].max() <= 1
    # black -> white -> black with custom positions, RGB independent: red channel follows x
    for k, v in (("stops", 3), ("even", False), ("color1", (0.0, 0.0, 0.0)), ("pos1", 0.0),
                 ("color2", (1.0, 1.0, 1.0)), ("pos2", 0.5), ("color3", (0.0, 0.0, 0.0)), ("pos3", 1.0),
                 ("mode", 1)):
        clip.set_effect_value(inst.uid, k, v)
    pump(services, 0.05)
    out = _clip_px(services, clip).astype(int)
    row = out[90, :, 0]
    assert row[0] < 15 and row[-1] < 15 and row[160] > 235     # tent over the red ramp
    clip.remove_effect(inst.uid)


def test_noise_bands_are_horizontal_stripes(services, gradient_clip):
    clip, _ = gradient_clip
    base = _clip_px(services, clip).astype(int)
    inst = clip.add_effect("noise_bands")
    clip.set_effect_value(inst.uid, "bands", 20.0)
    clip.set_effect_value(inst.uid, "blend", 1)        # Add: offset = noise - 0.5, constant per row
    clip.set_effect_value(inst.uid, "softness", 0.0)
    pump(services, 0.05)
    diff = _clip_px(services, clip).astype(int) - base
    assert np.abs(diff).max() > 20
    middle = diff[50, 100:220, 1]                       # one row, unclipped green values
    assert middle.max() - middle.min() <= 2             # same offset along a row
    clip.remove_effect(inst.uid)


def test_edge_overlay_color_and_width(services, gradient_clip):
    clip, _ = gradient_clip
    base = _clip_px(services, clip).astype(int)
    inst = clip.add_effect("edge")
    for k, v in (("overlay", True), ("edge_color", (0.0, 1.0, 0.0)), ("strength", 6.0), ("width", 4.0)):
        clip.set_effect_value(inst.uid, k, v)
    pump(services, 0.05)
    out = _clip_px(services, clip).astype(int)
    # the gradient has a weak but steady slope: edges show up green over the picture, image kept elsewhere
    assert (out[..., 1] - base[..., 1]).mean() > 5
    clip.remove_effect(inst.uid)


def test_displace_horizontal_only_keeps_rows(services, gradient_clip):
    clip, _ = gradient_clip
    base = _clip_px(services, clip).astype(int)
    inst = clip.add_effect("displace")
    for k, v in (("amount", 60.0), ("weight_y", 0.0), ("wrap", 0)):
        clip.set_effect_value(inst.uid, k, v)
    pump(services, 0.05)
    out = _clip_px(services, clip).astype(int)
    assert np.abs(out[..., 0] - base[..., 0]).max() > 10      # red (x ramp) moved
    assert np.abs(out[..., 1] - base[..., 1]).max() <= 2      # green (y ramp) untouched
    clip.remove_effect(inst.uid)


def test_trails_drift_moves_trail_up(services, gradient_clip):
    clip, _ = gradient_clip
    base = _clip_px(services, clip).astype(int)
    inst = clip.add_effect("trails")
    for k, v in (("mode", 1), ("amount", 0.99), ("drift_y", 4.0)):
        clip.set_effect_value(inst.uid, k, v)
    pump(services, 0.4)
    out = _clip_px(services, clip).astype(int)
    # green grows downwards; brighter rows from below are pulled up and kept by Lighten
    assert out[60:120, :, 1].mean() > base[60:120, :, 1].mean() + 8
    clip.remove_effect(inst.uid)


def test_negate_and_exclusion_blend(services, gradient_clip):
    from lumina.core.enums import blend_index
    clip, layer = gradient_clip
    s = services.session
    assert blend_index("Negate") == 8 and blend_index("Exclusion") == 9
    top = s.layers.add_layer()
    top.set_clip(0, Clip(clip.media_id))
    top.trigger(0, transition=False)
    try:
        for mode, fn in (("Negate", lambda a: 1 - np.abs(1 - 2 * a)), ("Exclusion", lambda a: 2 * a - 2 * a * a)):
            top.set("blend_mode", mode)
            pump(services, 0.15)
            comp = services.engine.read_texture("composition").astype(float) / 255
            a = _clip_px(services, clip).astype(float) / 255
            assert np.abs(comp[90, 40:280, 0] - fn(a[90, 40:280, 0])).max() < 0.03, mode
    finally:
        s.layers.remove(top.uid)


def test_composition_effects_and_project_roundtrip(services, gradient_clip, tmp_path):
    from lumina.control.targets import resolve
    from lumina.project.io import load_project, save_project
    s = services.session
    before = services.engine.read_texture("composition").astype(int)
    inst = s.master_fx.add_effect("invert")
    pump(services, 0.1)
    after = services.engine.read_texture("composition").astype(int)
    assert np.abs(after[..., :3] - (255 - before[..., :3])).max() <= 2
    target = resolve(s, f"fx:{inst.uid}:amount")
    assert target is not None and "Composition" in target.label
    target.set(0.0)
    assert s.master_fx.effect(inst.uid).values["amount"] == 0.0
    path = tmp_path / "master.lumina"
    save_project(s, path)
    s.master_fx.clear()
    pump(services, 0.05)
    assert np.abs(services.engine.read_texture("composition").astype(int) - before).max() <= 2
    layers = s.layers.to_list()
    load_project(s, path, restore_output=False)
    assert [e.effect_id for e in s.master_fx.effects] == ["invert"]
    s.master_fx.clear()
    s.layers.load_list(layers)


def test_effect_thumbnail_render(services):
    img = np.zeros((54, 96, 4), np.uint8)
    img[..., 0] = 255
    img[..., 3] = 255
    from lumina.effects.base import EffectInstance
    out = services.engine.render_effect_thumbnail(img, [EffectInstance("invert")], (1920, 1080), (64, 36))
    assert out is not None and out.shape == (36, 64, 4)
    assert out[..., 0].max() < 5 and out[..., 1].min() > 250 and out[..., 2].min() > 250


def test_factory_presets_are_valid(tmp_path):
    from lumina.effects.base import EffectInstance
    from lumina.effects.presets import PresetLibrary
    lib = PresetLibrary(tmp_path)
    lib.load_user_presets()
    names = [n for n in lib.names() if n.startswith("RazziaCam")]
    assert len(names) == 5
    for name in names:
        for raw in lib.get(name):
            inst = EffectInstance.from_dict(raw, keep_uid=False)
            assert inst.definition is not None, (name, inst.effect_id)
            unknown = set(raw["values"]) - {p.name for p in inst.definition.params}
            assert not unknown, (name, inst.effect_id, unknown)
    ghost = lib.instances("RazziaCam C - Ghost")
    gm = ghost[-1]
    assert gm.values["color2"] == (0.0, 0.8, 0.547) and gm.values["even"] is False
    assert not list(tmp_path.iterdir())             # factory presets are not written to disk


def test_clip_mix_effects_follow_the_active_clip(services, gradient_clip):
    from lumina.control.targets import resolve
    clip, layer = gradient_clip
    s = services.session
    plain = services.engine.read_texture("composition").astype(int)
    other = Clip(clip.media_id)
    layer.set_clip(1, other)
    inst = clip.mix_fx.add_effect("invert")
    try:
        pump(services, 0.1)
        inverted = services.engine.read_texture("composition").astype(int)
        assert np.abs(inverted[..., :3] - (255 - plain[..., :3])).max() <= 2
        # switching to a clip without mix effects switches the look off
        layer.trigger(1, transition=False)
        pump(services, 0.1)
        assert np.abs(services.engine.read_texture("composition").astype(int) - plain).max() <= 2
        layer.trigger(0, transition=False)
        pump(services, 0.1)
        assert np.abs(services.engine.read_texture("composition").astype(int) - inverted).max() <= 2
        # addressable for modulation / MIDI, saved with the clip, copied with new uids
        assert "Mix FX" in resolve(s, f"fx:{inst.uid}:amount").label
        restored = Clip.from_dict(clip.to_dict())
        assert [e.effect_id for e in restored.mix_fx.effects] == ["invert"]
        dup = clip.copy()
        assert dup.mix_fx.effects[0].uid != inst.uid
    finally:
        clip.mix_fx.clear()
        layer.remove_clip(1)


def test_frame_based_effects_follow_render_rate(services):
    """Trails/Delay RGB are specified per 1/60 s: at 30 fps one frame counts double."""
    engine = services.engine
    old = engine.fps_limit
    try:
        engine.set_fps_limit(30)
        assert engine.frame_rate_factor == pytest.approx(2.0)
        pump(services, 0.05)
        assert engine.fx_ctx["rate"] == pytest.approx(2.0)
        prep = get_effect("delay_rgb").prepare
        assert prep({"delay": 4}, {"rate": 2.0})["_hist"] == [2, 4]
        assert prep({"delay": 4}, {"rate": 1.0})["_hist"] == [4, 8]
        assert prep({"delay": 1}, {"rate": 2.0})["_hist"] == [1, 2]
        trails = get_effect("trails")
        assert "u_rate" in trails.glsl
    finally:
        engine.set_fps_limit(old)
