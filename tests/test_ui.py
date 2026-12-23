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


def test_inspector_mix_effects_section(window, services):
    w, l1, l2 = window
    deck = services.session.layers
    deck.select_clip(l1.uid, 0)
    insp = w.inspector
    clip = l1.clip_at(0)
    assert insp.mix_editor.target is clip.mix_fx and insp.sec_mix.isEnabled()
    clip.mix_fx.add_effect("gradient_map")
    assert len(insp.mix_editor.cards) == 1 and "(1)" in insp.sec_mix.header.text()
    clip.mix_fx.clear()
    assert not insp.mix_editor.cards


def test_grid_still_thumbnails_refresh_on_launch(window, services):
    """No live video in the grid: a still is grabbed when a clip starts, the grid does not repaint
    periodically while clips play."""
    from PySide6.QtCore import QEvent, QObject
    w, l1, l2 = window
    grid = w.grid
    services.thumbnails.wait(5000)
    services.app.processEvents()
    clip = l1.clip_at(2)                                   # clip.mkv
    library_still = grid.clip_image(clip)
    assert library_still is not None and clip.uid not in grid._snapshots
    def launch_and_wait():
        l1.trigger(2, transition=False)
        assert clip.uid in grid._snap_pending
        for _ in range(40):                                # the source may need a moment to decode
            pump(services, 0.1)
            grid._take_snapshots()
            if clip.uid not in grid._snap_pending:
                break
        return grid._snapshots.get(clip.uid)

    snap = launch_and_wait()
    assert snap is not None and grid.clip_image(clip) is snap and clip.uid not in grid._snap_pending

    class Count(QObject):
        n = 0

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Paint:
                Count.n += 1
            return False
    counter = Count()
    grid.canvas.installEventFilter(counter)
    pump(services, 0.2)
    Count.n = 0
    pump(services, 1.0)                                    # clip keeps playing
    grid.canvas.removeEventFilter(counter)
    assert Count.n <= 1
    # a restart grabs a new still
    l1.clear(transition=False)
    pump(services, 0.1)
    assert launch_and_wait() is not snap
    l1.clear(transition=False)


def test_library_static_thumbnails_and_cam_label(window, services):
    from lumina.media.item import CAMERA
    from lumina.ui.library_panel import live_label
    w, *_ = window
    services.thumbnails.wait(5000)
    services.app.processEvents()
    s = services.session
    video = next(i for i in s.media if i.is_video)
    assert len(services.thumbnails.frames(video.uid)) == 1
    cam = s.media.add_live(CAMERA, "dummy-device", "Test Cam")
    try:
        assert live_label(cam) == "Cam"
        assert not hasattr(w.library, "tick")             # no animation timer
        w.library.view.viewport().repaint()               # paints without touching the camera
        assert services.thumbnails.frames(cam.uid) == []
    finally:
        s.media.remove(cam.uid)


def test_performance_defaults(window, services):
    from lumina.core import performance as perf
    from lumina.render.views import TextureView
    from lumina.session import Session
    w, *_ = window
    assert Session().composition_size == perf.DEFAULT_COMPOSITION_SIZE == (1280, 720)
    assert services.engine.fps_limit == pytest.approx(30.0) and TextureView.max_hz == 30.0
    panel = w.output_panel
    panel.apply_render_fps(60)
    panel.apply_preview_hz(15)
    try:
        assert services.engine.fps_limit == pytest.approx(60.0) and perf.render_fps() == 60
        assert TextureView.max_hz == 15.0 and perf.preview_hz() == 15
        assert panel.render_rate.currentData() == 60
    finally:
        panel.apply_render_fps(perf.DEFAULT_RENDER_FPS)
        panel.apply_preview_hz(perf.DEFAULT_PREVIEW_HZ)
    # "Match source" takes the selected clip's medium size
    deck = services.session.layers
    l1 = window[1]
    deck.select_clip(l1.uid, 2)                           # clip.mkv
    item = services.session.media.get(l1.clip_at(2).media_id)
    old = services.session.composition_size
    panel._comp_preset(panel.comp_preset.findData("source"))
    assert services.session.composition_size == (item.width & ~1, item.height & ~1)
    services.session.set_composition_size(*old)
