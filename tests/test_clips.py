"""Clip grid: models, transform math, transitions, crossfader, columns, project migration (+GPU checks)."""

import json
import time

import numpy as np
import pytest

from lumina.clips.clip import Clip
from lumina.clips.transform import Transform, clip_corners, inverse_uv_matrix


# --------------------------------------------------------------------------- pure models
def test_transform_matrix_identity_and_ops():
    t = Transform()
    corners = clip_corners(t.values(), (1920, 1080), (1920, 1080), "fit")
    assert np.allclose(corners, [[0, 0], [1920, 0], [1920, 1080], [0, 1080]])
    t.set("pos_x", 0.25)      # quarter width to the right
    t.set("scale", 0.5)
    c = clip_corners(t.values(), (1920, 1080), (1920, 1080), "fit")
    assert np.allclose(c[0], [960 + 480 - 480, 540 - 270])
    inv = inverse_uv_matrix(t.values(), (1920, 1080), (1920, 1080), "fit")
    # composition centre of the clip (uv 0.75, 0.5) maps to source centre
    p = inv @ np.array([0.75, 0.5, 1.0])
    assert np.allclose(p[:2] / p[2], [0.5, 0.5])
    t.set("scale", 0.0)
    assert inverse_uv_matrix(t.values(), (100, 100), (100, 100), "fit") is None


def test_transform_rotation_keeps_pixel_aspect_and_anchor():
    t = Transform(rotation=90.0)
    c = clip_corners(t.values(), (1920, 1080), (1920, 1080), "fit")
    w = np.linalg.norm(c[1] - c[0])
    h = np.linalg.norm(c[3] - c[0])
    assert w == pytest.approx(1920) and h == pytest.approx(1080)
    # anchor top-left: rotating around it keeps that corner in place
    t2 = Transform(rotation=45.0, anchor_x=-0.5, anchor_y=-0.5)
    c2 = clip_corners(t2.values(), (1920, 1080), (1920, 1080), "fit")
    assert np.allclose(c2[0], [0, 0])


def test_clip_copy_is_independent(qapp):
    from lumina.effects.builtin import register_builtin_effects
    register_builtin_effects()
    c = Clip("m1")
    fx = c.add_effect("blur")
    c.set_effect_value(fx.uid, "radius", 20)
    c.set("transform.scale", 2.0)
    d = c.copy()
    assert d.uid != c.uid and d.effects[0].uid != fx.uid
    d.set_effect_value(d.effects[0].uid, "radius", 3)
    d.set_transform("scale", 0.5)
    assert c.effects[0].values["radius"] == 20 and c.transform.scale == 2.0


def test_layer_clips_and_compat_api(qapp):
    from lumina.layers.stack import LayerStack
    from lumina.effects.builtin import register_builtin_effects
    register_builtin_effects()
    stack = LayerStack()
    layer = stack.add_layer("media-a")          # 0.1 API: creates + activates a clip
    assert layer.active_clip is not None and layer.media_id == "media-a"
    fx = layer.add_effect("hue")                # goes to the active clip
    assert layer.active_clip.effects[0] is fx
    layer.set_clip(1, Clip("media-b"))
    layer.set_clip(2, Clip("media-a"))          # same source twice, own settings
    layer.clips[2].add_effect("invert")
    layer.trigger(1, transition=False)
    assert layer.media_id == "media-b" and layer.effects == []
    layer.trigger(0, transition=False)
    assert layer.effects[0] is fx               # effects stay with their clip
    layer.trigger(5)                            # empty slot clears the layer
    assert layer.active_clip is None


def test_columns_launch_insert_remove(qapp):
    from lumina.layers.stack import LayerStack
    stack = LayerStack()
    l1, l2 = stack.add_layer(), stack.add_layer()
    l1.set_clip(0, Clip("a"))
    l1.set_clip(1, Clip("b"))
    l2.set_clip(1, Clip("c"))
    stack.launch_column(1)
    assert l1.active_clip.media_id == "b" and l2.active_clip.media_id == "c"
    stack.launch_column(0)
    assert l1.active_clip.media_id == "a" and l2.active_clip is None
    stack.add_column(0)
    assert l1.clip_at(1).media_id == "a" and l1.clip_at(2).media_id == "b" and l1.active_column == 1
    stack.remove_column(0)
    assert l1.clip_at(0).media_id == "a"
    new_col = stack.duplicate_column(1)
    assert l2.clip_at(new_col).media_id == "c" and l2.clip_at(new_col) is not l2.clip_at(1)
    moved = stack.move_clip(l1.uid, 0, l2.uid, 0)
    assert moved.media_id == "a" and l1.clip_at(0) is None and l2.clip_at(0) is moved
    copy = stack.move_clip(l2.uid, 0, l1.uid, 3, copy=True)
    assert copy.media_id == "a" and l2.clip_at(0) is not None


def test_transition_lifecycle(qapp):
    from lumina.layers.stack import LayerStack
    stack = LayerStack()
    stack.set_transition("Crossfade", 1.0)
    layer = stack.add_layer()
    layer.set_clip(0, Clip("a"))
    layer.set_clip(1, Clip("b"))
    layer.trigger(0, transition=False)
    layer.trigger(1, now=100.0)
    assert layer.transition_from is layer.clip_at(0)
    assert [c.media_id for c in layer.live_clips()] == ["b", "a"]
    assert layer.transition_progress(100.5) == pytest.approx(0.5)
    layer.update_transition(101.1)
    assert layer.transition_from is None and len(layer.live_clips()) == 1


def test_beat_clock_tap_and_phase():
    from lumina.sync.clock import BeatClock
    clock = BeatClock(120)
    for i in range(5):
        clock.tap(now=10.0 + i * 0.5)      # 120 BPM taps
    assert clock.bpm == pytest.approx(120.0)
    for i in range(5):
        clock.tap(now=20.0 + i * 0.4)      # 150 BPM
    assert clock.bpm == pytest.approx(150.0)
    assert clock.beat(21.6) == pytest.approx(round(clock.beat(21.6)))   # tap aligned the phase
    b = clock.beat(30.0)
    clock.set_bpm(100, now=30.0)
    assert clock.beat(30.0) == pytest.approx(b)    # tempo change keeps the phase


def test_modulation_engine_lfo_and_controls():
    from lumina.core.params import FloatParam
    from lumina.modulation.engine import ModulationEngine
    from lumina.modulation.model import ModulationModel, Modulator
    from lumina.sync.clock import BeatClock

    class Analyzer:
        def levels(self):
            return {"bass": 0.8}

    model, clock = ModulationModel(), BeatClock(60)
    eng = ModulationEngine(model, clock, Analyzer())
    spec = FloatParam("scale", "Scale", 1.0, 0.0, 8.0)
    model.add(Modulator("clip:x:transform.scale", "audio.bass", mode="range", min=0.0, max=0.5))
    eng.update(now=clock._origin)
    assert eng.apply("clip:x:transform.scale", 1.0, spec) == pytest.approx(0.8 * 0.5 * 8.0)
    model.add(Modulator("fx:e:amount", "lfo.square", mode="add", amount=0.5, division="1/4"))
    p = FloatParam("amount", "A", 0.0)
    eng.update(now=clock._origin + 0.25)   # first half of a beat at 60 BPM -> square high
    assert eng.apply("fx:e:amount", 0.2, p) == pytest.approx(0.7)
    eng.update(now=clock._origin + 0.75)
    assert eng.apply("fx:e:amount", 0.2, p) == pytest.approx(0.2)
    model.add(Modulator("layer:l:opacity", "midi:cc:1:7", mode="range"))
    eng.set_control("midi:cc:1:7", 0.25)
    eng.update()
    assert eng.apply("layer:l:opacity", 1.0, FloatParam("o", "o", 1.0)) == pytest.approx(0.25)
    assert eng.apply("unmodulated", 0.3, p) == 0.3


def test_v1_project_migration(tmp_path, qapp, sample_video):
    from lumina.effects.builtin import register_builtin_effects
    from lumina.project.io import load_project, save_project
    from lumina.session import Session
    register_builtin_effects()
    v1 = {
        "format": "lumina-project", "version": 1, "app_version": "0.1.0",
        "composition": {"width": 1280, "height": 720},
        "media": [{"uid": "m1", "path": str(sample_video), "name": "vid"}],
        "layers": [
            {"uid": "L1", "name": "Base", "media_id": "m1", "opacity": 0.5, "volume": 1.0, "blend_mode": "Screen",
             "fit_mode": "fill", "visible": True, "muted": False, "loop": False, "playing": True,
             "effects": [{"uid": "e1", "effect": "blur", "enabled": True, "values": {"radius": 9}}]},
            {"uid": "L2", "name": "Surface", "media_id": "m1", "opacity": 1, "volume": 1, "blend_mode": "Normal",
             "fit_mode": "fit", "visible": False, "muted": False, "loop": True, "playing": True, "effects": []},
            {"uid": "L3", "name": "Empty", "media_id": None, "opacity": 1, "volume": 1, "blend_mode": "Normal",
             "fit_mode": "fit", "visible": True, "muted": False, "loop": True, "playing": True, "effects": []},
        ],
        "current_layer": "L1",
        "mapping": {"enabled": True, "test_pattern": False, "canvas_size": [1920, 1080], "surfaces": [
            {"uid": "s1", "name": "Wall", "kind": "rect", "points": [[0, 0], [1, 0], [1, 1], [0, 1]],
             "source": "L2"}]},
        "output": {}, "presets": {},
    }
    path = tmp_path / "old.lumina"
    path.write_text(json.dumps(v1), encoding="utf-8")
    s = Session(preset_dir=tmp_path)
    assert load_project(s, path) == []
    base, surf, empty = s.layers.layers
    assert base.opacity == 0.5 and base.blend_mode == "Screen"
    assert base.active_clip.media_id == "m1" and base.active_clip.fit_mode == "fill" and not base.active_clip.loop
    assert base.active_clip.effects[0].values["radius"] == 9
    assert surf.active_clip.fit_mode == "stretch"          # migrated: surface layers fill their canvas
    assert empty.active_clip is None and not empty.clips
    assert s.mapping.surfaces[0].source == "L2"
    # round trip in the new format keeps everything
    out = tmp_path / "new.lumina"
    base.set_clip(3, Clip("m1"))
    base.clips[3].set("transform.rotation", 33)
    s.crossfader.set("position", 0.4)
    s.clock.set_bpm(128)
    save_project(s, out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["version"] == 2
    s2 = Session(preset_dir=tmp_path)
    load_project(s2, out)
    b2 = s2.layers.layers[0]
    assert b2.clips[3].transform.rotation == 33 and b2.active_column == 0
    assert s2.crossfader.position == pytest.approx(0.4) and s2.clock.bpm == pytest.approx(128)
    assert len(s2.layers.columns) >= 4


# --------------------------------------------------------------------------- GPU
from conftest import pump  # noqa: E402


def _image(services, tmp_path, color, name):
    from PySide6.QtGui import QColor, QImage
    img = QImage(64, 36, QImage.Format.Format_RGBA8888)
    img.fill(QColor(*color))
    path = tmp_path / f"{name}.png"
    img.save(str(path))
    [item] = services.session.media.import_files([path])
    return item


def test_gpu_transform_transition_crossfader(services, tmp_path):
    s = services.session
    s.mapping.set_enabled(False)
    s.set_composition_size(320, 180)
    red = _image(services, tmp_path, (255, 0, 0), "red")
    blue = _image(services, tmp_path, (0, 0, 255), "blue")
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(red.uid))
    layer.set_clip(1, Clip(blue.uid))
    layer.trigger(0, transition=False)
    clip = layer.clip_at(0)
    clip.set("transform.scale", 0.5)
    clip.set("transform.pos_x", 0.25)
    pump(services, 0.3)
    comp = services.engine.read_texture("composition")
    assert comp[90, 240, 0] > 200 and comp[90, 240, 2] < 30      # clip moved to the right half
    assert comp[90, 60, :3].max() < 10                          # left half empty
    clip.reset_transform()
    # crossfade transition over 1 s: midway both colours
    layer.set("transition", "Crossfade")
    layer.set("transition_duration", 1.0)
    layer.trigger(1)
    t_mid = layer.transition_start + 0.5
    while time.perf_counter() < t_mid:
        services.app.processEvents()
        time.sleep(0.01)
    pump(services, 0.02)
    mid = services.engine.read_texture("composition")[90, 160]
    assert 60 < mid[0] < 200 and 60 < mid[2] < 200, mid
    pump(services, 0.8)
    end = services.engine.read_texture("composition")[90, 160]
    assert end[2] > 240 and end[0] < 15
    # crossfader A=column 0 (red), B=column 1 (blue)
    xf = s.crossfader
    xf.set("column_a", 0); xf.set("column_b", 1); xf.set("enabled", True); xf.set("position", 0.0)
    pump(services, 0.3)
    assert services.engine.read_texture("composition")[90, 160, 0] > 240
    xf.set("position", 1.0)
    pump(services, 0.1)
    assert services.engine.read_texture("composition")[90, 160, 2] > 240
    xf.set("enabled", False)
    s.layers.remove(layer.uid)
    s.set_composition_size(1920, 1080)


def test_gpu_shared_source_two_layers_effects(services, sample_video):
    """The same video in two layers with different effects; clip previews render too."""
    s = services.session
    [item] = s.media.import_files([sample_video])
    l1 = s.layers.add_layer()
    l2 = s.layers.add_layer()
    l1.set_clip(0, Clip(item.uid)); l1.trigger(0, transition=False)
    l2.set_clip(0, Clip(item.uid)); l2.trigger(0, transition=False)
    l2.clip_at(0).add_effect("invert")
    l2.set("opacity", 0.5)
    pump(services, 0.8)
    a = services.engine.read_texture(f"layer:{l1.uid}")
    b = services.engine.read_texture(f"layer:{l2.uid}")
    assert a is not None and b is not None and a[..., :3].mean() > 2 and b[..., :3].mean() > 2
    assert abs(float(a[..., :3].mean()) - float(b[..., :3].mean())) > 10     # invert differs
    src1 = services.playback.source_for(l1.uid)
    src2 = services.playback.source_for(l2.uid)
    assert src1 is not None and src2 is not None and src1 is not src2
    s.layers.remove(l1.uid)
    s.layers.remove(l2.uid)
