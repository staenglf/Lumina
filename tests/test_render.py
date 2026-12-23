"""GPU pipeline tests (need an OpenGL 3.3 capable driver)."""

import time

import numpy as np
import pytest

from lumina.app import configure_opengl


@pytest.fixture(scope="module")
def services(sample_video):
    configure_opengl()
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from lumina.app import Services, init_effects
    init_effects()
    s = Services(audio=False)
    assert s.start(), "engine failed to initialise"
    s.engine.stop()  # drive rendering manually
    s.app = app
    yield s
    s.shutdown()


def pump(services, seconds=0.5):
    end = time.time() + seconds
    while time.time() < end:
        services.app.processEvents()
        services.engine.render()
        time.sleep(0.01)


def test_all_effects_compile(services):
    from lumina.effects.base import all_effects
    failed = [d.id for d in all_effects() if not services.engine.compile_effect(d)]
    assert not failed, f"effects failed to compile: {failed}"
    assert len(all_effects()) >= 18


def test_composite_and_effects(services, sample_video):
    session = services.session
    [item] = session.media.import_files([sample_video])
    l1 = session.layers.add_layer(item.uid)
    l2 = session.layers.add_layer(item.uid)
    l2.set("blend_mode", "Difference")
    l2.set("opacity", 0.5)
    for eid in ("hue", "blur", "rgb_split", "edge", "vignette", "noise"):
        l2.add_effect(eid)
    pump(services, 1.0)
    comp = services.engine.read_texture("composition")
    from lumina.core.performance import DEFAULT_COMPOSITION_SIZE
    assert comp is not None and comp.shape[:2] == DEFAULT_COMPOSITION_SIZE[::-1]
    assert comp[..., :3].mean() > 2, "composition is black"
    # mapping disabled -> output shows the composition
    session.mapping.set_enabled(False)
    pump(services, 0.2)
    out = services.engine.read_texture("output")
    assert out[..., :3].mean() > 2


def test_mapping_surfaces(services):
    from lumina.mapping.surface import Surface
    session = services.session
    mapping = session.mapping
    mapping.set_enabled(True)
    mapping.set_canvas_size((800, 600))
    left = Surface.rectangle("Wall", 0.05, 0.05, 0.45, 0.95)
    right = Surface.ellipse("Table", 0.75, 0.5, 0.2, 0.3)
    right.source = session.layers.layers[0].uid
    # perspective: drag a corner
    left.move_vertex(1, (0.5, 0.2))
    mapping.add(left)
    mapping.add(right)
    pump(services, 0.5)
    out = services.engine.read_texture("output")
    assert out.shape[:2] == (600, 800)
    # outside of all surfaces must be black, inside must have content
    import os
    if os.environ.get("LUMINA_DUMP"):
        from PySide6.QtGui import QImage
        for which in ("output", "composition"):
            a = services.engine.read_texture(which)
            QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format.Format_RGBA8888).save(
                os.path.join(os.environ["LUMINA_DUMP"], f"test_{which}.png"))

    def patch(y, x, r=20):
        return out[y - r:y + r, x - r:x + r, :3]

    assert patch(570, 400).max() == 0            # bottom centre: gap between the shapes
    assert patch(450, 200).mean() > 5            # inside wall (centre column = video area of the composition)
    assert patch(300, 600).mean() > 5            # inside ellipse
    assert patch(30, 770, 10).max() == 0         # top-right corner outside ellipse
    mapping.set_test_pattern(True)
    pump(services, 0.2)
    out = services.engine.read_texture("output")
    assert patch(300, 600).mean() > 5
    mapping.set_test_pattern(False)
