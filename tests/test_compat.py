"""Compatibility: a project saved by Lumina 0.1 (format v1) loads, renders and re-saves as v2."""

import json
from pathlib import Path

import pytest
from conftest import pump

from lumina.project.io import FORMAT_VERSION, load_project, save_project

DATA = Path(__file__).parent / "data" / "v1_project.lumina"


@pytest.fixture()
def v1_file(tmp_path, testmedia):
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for m in data["media"]:                      # point the media at this checkout's testmedia folder
        m["path"] = str(testmedia / Path(m["path"]).name)
    path = tmp_path / "old.lumina"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_v1_project_loads_renders_and_resaves(services, v1_file, tmp_path):
    s = services.session
    s.clear()
    warnings = load_project(s, v1_file, restore_output=False)
    assert not warnings, warnings
    names = [l.name for l in s.layers]
    assert names == ["Base", "Surface content", "Empty"]
    base, surf_layer, empty = s.layers.layers
    assert base.opacity == pytest.approx(0.8) and base.blend_mode == "Screen"
    clip = base.active_clip
    assert clip is not None and s.media.get(clip.media_id).name == "clip"
    assert [e.effect_id for e in base.effects] == ["hue", "invert"]
    assert base.effects[0].values["shift"] == pytest.approx(45.0)
    assert base.effects[0].values["speed"] == 0.0              # new parameter gets its default
    assert surf_layer.visible is False and surf_layer.active_clip.fit_mode == "stretch"   # v1 surface look kept
    assert empty.active_clip is None and not empty.clips
    wall = next(x for x in s.mapping.surfaces if x.name == "Wall")
    assert wall.source == surf_layer.uid
    assert s.composition_size == (1280, 720)
    # renders
    s.mapping.set_enabled(True)
    pump(services, 1.0)
    out = services.engine.read_texture("output")
    assert out is not None and out[..., :3].mean() > 5
    # re-save as current format and reload
    new = tmp_path / "new.lumina"
    save_project(s, new)
    assert json.loads(new.read_text(encoding="utf-8"))["version"] == FORMAT_VERSION
    s.clear()
    assert not load_project(s, new, restore_output=False)
    assert [l.name for l in s.layers] == names
    assert s.layers.layers[0].effects[0].values["shift"] == pytest.approx(45.0)
    s.clear()
    s.set_composition_size(1920, 1080)
