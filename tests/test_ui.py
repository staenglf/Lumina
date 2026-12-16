"""Main window interaction: clip grid clicks, column launch, transform gizmo, keyboard, context menus."""

import pytest
from conftest import pump
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from lumina.clips.clip import Clip


@pytest.fixture(scope="module")
def window(services, testmedia):
    from PySide6.QtCore import QSettings
    from lumina.ui.main_window import MainWindow
    services.app.setOrganizationName("LuminaTest")
    QSettings().clear()
    w = MainWindow(services)
    w.resize(1500, 900)
    w.show()
    s = services.session
    s.mapping.set_enabled(False)
    items = s.media.import_files([testmedia / "pattern.jpg", testmedia / "animated.gif", testmedia / "clip.mkv"])
    l1 = s.layers.add_layer()
    l2 = s.layers.add_layer()
    for col, it in enumerate(items):
        l1.set_clip(col, Clip(it.uid))
        l2.set_clip(col, Clip(it.uid))
    pump(services, 0.3)
    yield w, l1, l2
    s.set_modified(False)
    w.close()
    for layer in list(s.layers):
        s.layers.remove(layer.uid)


def _cell_center(grid, layer, col):
    rows = grid.canvas.rows()
    return grid.canvas.cell_rect(rows.index(layer), col).center()


def test_grid_click_launch_and_select(window, services):
    w, l1, l2 = window
    grid = w.grid
    QTest.mouseClick(grid.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     _cell_center(grid, l1, 1))
    assert l1.active_column == 1
    deck = services.session.layers
    assert deck.current is l1 and deck.selected_column == 1
    # Ctrl+click selects without launching
    QTest.mouseClick(grid.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                     _cell_center(grid, l1, 2))
    assert l1.active_column == 1 and deck.selected_column == 2
    assert w.inspector.clip is l1.clip_at(2)
    # column header launches every layer
    hx = int(2 * (grid.cell_w + 3) + grid.cell_w / 2)
    QTest.mouseClick(grid.colhead, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(hx, 10))
    assert l1.active_column == 2 and l2.active_column == 2


def test_grid_keyboard_copy_paste_delete(window, services):
    w, l1, l2 = window
    grid = w.grid
    deck = services.session.layers
    deck.select_clip(l1.uid, 0)
    l1.clip_at(0).add_effect("invert")
    grid.canvas.setFocus()
    QTest.keyClick(grid.canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    deck.select_clip(l1.uid, 4)
    QTest.keyClick(grid.canvas, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    pasted = l1.clip_at(4)
    assert pasted is not None and pasted is not l1.clip_at(0)
    assert [e.effect_id for e in pasted.effects] == ["invert"]
    assert pasted.effects[0].uid != l1.clip_at(0).effects[0].uid          # independent copy
    QTest.keyClick(grid.canvas, Qt.Key.Key_Delete)
    assert l1.clip_at(4) is None


def test_transform_gizmo_drag(window, services):
    w, l1, _ = window
    s = services.session
    w.tabs.setCurrentIndex(0)
    l1.trigger(0, transition=False)
    s.layers.select_clip(l1.uid, 0)
    clip = l1.clip_at(0)
    clip.set("transform.scale", 0.5)
    pump(services, 0.3)
    view = w.composition.view
    r = view.content_rect()
    assert not r.isNull()
    center = r.center().toPoint()
    QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center)
    QTest.mouseMove(view, center + QPoint(40, 0))
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, center + QPoint(40, 0))
    W = s.composition_size[0]
    expected = 40 * W / r.width() / W
    assert clip.transform.pos_x == pytest.approx(expected, rel=0.1)
    assert clip.transform.pos_y == pytest.approx(0.0, abs=0.01)
    # arrow key nudge
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert clip.transform.pos_x == pytest.approx(expected - 10 / W, rel=0.1)
    clip.reset_transform()


def test_param_context_menu_offers_modulation_and_learn(window, services):
    w, l1, _ = window
    menu = QMenu()
    slider = type("S", (), {"address": f"layer:{l1.uid}:opacity"})()
    w._param_menu(menu, slider)
    texts = [a.text() for a in menu.actions()]
    assert any(t.startswith("Modulate") for t in texts) and "MIDI / OSC Learn" in texts
    learn = next(a for a in menu.actions() if a.text() == "MIDI / OSC Learn")
    learn.trigger()
    assert services.control.learn_target == f"layer:{l1.uid}:opacity"
    services.control.inject_midi([0xB0, 21, 64])
    services.control.process()
    assert services.session.control.for_target(f"layer:{l1.uid}:opacity")
    assert w._is_controlled(f"layer:{l1.uid}:opacity")


def test_grid_click_on_running_clip_stops_it(window, services):
    w, l1, l2 = window
    grid = w.grid
    QTest.mouseClick(grid.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     _cell_center(grid, l2, 0))
    assert l2.active_column == 0
    QTest.mouseClick(grid.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     _cell_center(grid, l2, 0))
    assert l2.active_column is None
    # Ctrl+click on a running clip only selects it
    l2.trigger(0, transition=False)
    QTest.mouseClick(grid.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                     _cell_center(grid, l2, 0))
    assert l2.active_column == 0


def test_slider_double_click_types_value(window, services):
    from lumina.ui.widgets import ValueSlider
    s = ValueSlider("Amount", 0.0, 100.0, 25.0, decimals=1, suffix=" px")
    s.resize(200, 20)
    s.show()
    got = []
    s.valueChanged.connect(got.append)
    QTest.mouseDClick(s, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(180, 10))
    assert s.value() == 25.0                       # the first click's jump is undone
    assert s._editor is not None and s._editor.text() == "25.0"
    s._editor.setText("42,5 px")
    QTest.keyClick(s._editor, Qt.Key.Key_Return)
    assert s.value() == 42.5 and s._editor is None
    s.start_inline_edit().setText("7")
    QTest.keyClick(s._editor, Qt.Key.Key_Escape)
    assert s.value() == 42.5
    s.close()


def test_inspector_sections_collapse(window, services):
    from PySide6.QtCore import QSettings
    w, l1, l2 = window
    insp = w.inspector
    for sec in (insp.sec_effects, insp.sec_transform, insp.sec_playback, insp.sec_transition, insp.sec_master):
        expanded = sec.is_expanded()
        sec.header.click()
        assert sec.is_expanded() != expanded and sec.body.isVisible() != expanded
        assert str(QSettings().value(f"ui/sections/{sec.key}")).lower() in ("true", "false")
        sec.header.click()
        assert sec.is_expanded() == expanded


def test_composition_effects_editor(window, services):
    w, l1, l2 = window
    s = services.session
    editor = w.inspector.master_editor
    s.master_fx.add_effect("gradient_map")
    assert len(editor.cards) == 1 and "(1)" in w.inspector.sec_master.header.text()
    s.master_fx.clear()
    assert not editor.cards


def test_grid_thumbnail_shows_effects(window, services):
    import numpy as np
    w, l1, l2 = window
    grid = w.grid
    services.thumbnails.wait(5000)
    services.app.processEvents()
    clip = l1.clip_at(0)
    raw = grid.clip_image(clip)
    assert raw is not None
    inst = clip.add_effect("invert")
    try:
        grid.clip_image(clip)                      # schedules the render
        grid._render_fx_thumbnails()
        img = grid.clip_image(clip)
        assert img is not None and img is not raw

        def mean_rgb(im):
            from PySide6.QtGui import QImage
            im = im.convertToFormat(QImage.Format.Format_RGBA8888)
            a = np.frombuffer(im.constBits(), np.uint8, count=im.sizeInBytes()).reshape(im.height(), -1)
            return a[:, :im.width() * 4].reshape(im.height(), im.width(), 4)[..., :3].mean()
        assert abs(mean_rgb(img) - (255 - mean_rgb(raw))) < 12
        # changing a parameter invalidates the thumbnail
        clip.set_effect_value(inst.uid, "amount", 0.0)
        assert grid.clip_image(clip) is img and clip.uid in grid._fx_pending
        grid._render_fx_thumbnails()
        assert abs(mean_rgb(grid.clip_image(clip)) - mean_rgb(raw)) < 12
    finally:
        clip.remove_effect(inst.uid)
