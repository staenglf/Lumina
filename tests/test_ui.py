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
