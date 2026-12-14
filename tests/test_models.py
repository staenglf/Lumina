import json

import numpy as np
import pytest

from lumina.core.enums import fit_scale
from lumina.core.params import FloatParam, ColorParam, ChoiceParam
from lumina.mapping import geometry as geo
from lumina.mapping.surface import Surface


def test_fit_scale_modes():
    # 16:9 content into a 1:1 container
    assert fit_scale(1600, 900, 1000, 1000, "fit") == pytest.approx((1.0, 16 / 9))
    assert fit_scale(1600, 900, 1000, 1000, "fill") == pytest.approx((9 / 16, 1.0))
    assert fit_scale(1600, 900, 1000, 1000, "stretch") == (1.0, 1.0)


def test_param_coercion():
    p = FloatParam("a", "A", 0.5, 0, 1)
    assert p.coerce(3) == 1.0 and p.coerce("x") == 0.5
    c = ColorParam("c", "C")
    assert c.coerce([2, -1, 0.5]) == (1.0, 0.0, 0.5)
    ch = ChoiceParam("m", "M", ("a", "b"))
    assert ch.coerce(5) == 0


def test_homography_roundtrip():
    quad = np.array([[0.1, 0.2], [0.8, 0.1], [0.9, 0.9], [0.2, 0.7]])
    h = geo.homography(geo.UNIT_SQUARE, quad)
    assert np.allclose(geo.apply_homography(h, geo.UNIT_SQUARE), quad)
    inv = geo.quad_to_unit(quad)
    assert np.allclose(geo.apply_homography(inv, quad), geo.UNIT_SQUARE, atol=1e-9)


def test_degenerate_quad():
    assert geo.quad_to_unit(np.zeros((4, 2))) is None


def test_surface_rect_linked_warp_and_ops():
    s = Surface.rectangle("A", 0.1, 0.1, 0.5, 0.5)
    assert s.warp_linked and np.allclose(s.warp, s.points)
    s.move_vertex(2, (0.6, 0.7))
    assert np.allclose(s.warp[2], (0.6, 0.7))
    s.translate(0.1, 0)
    assert np.allclose(s.points, s.warp)
    before = s.points.copy()
    s.rotate(np.pi / 2, (1920, 1080))
    s.rotate(-np.pi / 2, (1920, 1080))
    assert np.allclose(s.points, before)


def test_surface_rotation_preserves_pixel_shape():
    s = Surface.rectangle("A", 0.4, 0.4, 0.6, 0.6)
    canvas = (1920, 1080)
    w0 = np.linalg.norm((s.points[1] - s.points[0]) * canvas)
    s.rotate(0.7, canvas)
    w1 = np.linalg.norm((s.points[1] - s.points[0]) * canvas)
    assert w0 == pytest.approx(w1)


def test_ellipse_edit_becomes_polygon():
    s = Surface.ellipse("E", 0.5, 0.5, 0.2, 0.2, 16)
    assert not s.warp_linked
    s.move_vertex(0, (0.9, 0.5))
    assert s.kind == "polygon"
    assert s.contains((0.5, 0.5))


def test_surface_serialization():
    s = Surface.polygon("P", [[0, 0], [1, 0], [0.5, 1]])
    s.source, s.opacity, s.blend_mode = "abc", 0.4, "Screen"
    d = json.loads(json.dumps(s.to_dict()))
    t = Surface.from_dict(d)
    assert t.source == "abc" and t.opacity == 0.4 and t.blend_mode == "Screen"
    assert np.allclose(t.points, s.points) and np.allclose(t.warp, s.warp)


def test_project_roundtrip(tmp_path, qapp, sample_video):
    from lumina.effects.builtin import register_builtin_effects
    from lumina.project.io import load_project, save_project
    from lumina.session import Session

    register_builtin_effects()
    session = Session(preset_dir=tmp_path / "presets")
    (tmp_path / "presets").mkdir()
    [item] = session.media.import_files([sample_video])
    layer = session.layers.add_layer(item.uid)
    layer.set("opacity", 0.3)
    layer.set("blend_mode", "Screen")
    fx = layer.add_effect("blur")
    layer.set_effect_value(fx.uid, "radius", 12)
    session.presets.save("MyBlur", layer.effects)
    surf = Surface.rectangle("Wall", 0.1, 0.1, 0.5, 0.5)
    surf.source = layer.uid
    session.mapping.add(surf)
    session.output.update(screen_name="X", fullscreen=False)
    path = tmp_path / "show.lumina"
    save_project(session, path)
    assert not session.modified

    other = Session(preset_dir=tmp_path / "presets2")
    (tmp_path / "presets2").mkdir()
    warnings = load_project(other, path)
    assert warnings == []
    [l2] = other.layers.layers
    assert l2.opacity == 0.3 and l2.blend_mode == "Screen" and l2.media_id == item.uid
    assert l2.effects[0].values["radius"] == 12
    assert other.mapping.surfaces[0].source == l2.uid
    assert other.output.screen_name == "X" and other.output.fullscreen is False
    assert "MyBlur" in other.presets.names()
    assert not other.modified
