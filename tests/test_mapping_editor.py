"""Mapping editor interaction tests with simulated mouse/keyboard input."""

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent


@pytest.fixture(scope="module")
def editor():
    from lumina.app import configure_opengl
    configure_opengl()
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from lumina.app import Services, init_effects
    init_effects()
    services = Services(audio=False)
    assert services.start()
    from lumina.ui.mapping_editor import MappingEditor
    ed = MappingEditor(services.engine, services.session.mapping)
    ed.resize(960 + 36, 540 + 36)   # canvas 1920x1080 -> exactly 0.5 px scale inside the margin
    ed.show()
    app.processEvents()
    ed.app = app
    yield ed
    ed.close()
    services.shutdown()


def _send(ed, kind, pos, button=Qt.MouseButton.LeftButton, mods=Qt.KeyboardModifier.NoModifier):
    p = QPointF(*pos)
    buttons = Qt.MouseButton.NoButton if kind == QMouseEvent.Type.MouseButtonRelease else button
    ev = QMouseEvent(kind, p, ed.mapToGlobal(p), button, buttons, mods)
    {QMouseEvent.Type.MouseButtonPress: ed.mousePressEvent,
     QMouseEvent.Type.MouseMove: ed.mouseMoveEvent,
     QMouseEvent.Type.MouseButtonRelease: ed.mouseReleaseEvent,
     QMouseEvent.Type.MouseButtonDblClick: ed.mouseDoubleClickEvent}[kind](ev)


def drag(ed, a, b, steps=5, mods=Qt.KeyboardModifier.NoModifier):
    _send(ed, QMouseEvent.Type.MouseButtonPress, a, mods=mods)
    for i in range(1, steps + 1):
        t = i / steps
        _send(ed, QMouseEvent.Type.MouseMove, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), mods=mods)
    _send(ed, QMouseEvent.Type.MouseButtonRelease, b, mods=mods)


def click(ed, p):
    _send(ed, QMouseEvent.Type.MouseButtonPress, p)
    _send(ed, QMouseEvent.Type.MouseButtonRelease, p)


def W(ed, x, y):
    """Normalized canvas coordinate -> widget position."""
    q = ed.to_widget((x, y))
    return q.x(), q.y()


def test_draw_rect_and_corner_pin(editor):
    m = editor.mapping
    m.clear()
    editor.set_tool("rect")
    drag(editor, W(editor, 0.1, 0.1), W(editor, 0.5, 0.6))
    assert len(m) == 1 and editor.tool == "select"
    s = m.current
    assert np.allclose(s.points[0], (0.1, 0.1), atol=0.01) and np.allclose(s.points[2], (0.5, 0.6), atol=0.01)
    # drag the top-right corner -> corner pin moves warp too
    drag(editor, W(editor, 0.5, 0.1), W(editor, 0.55, 0.05))
    assert np.allclose(s.points[1], (0.55, 0.05), atol=0.01)
    assert np.allclose(s.warp, s.points)
    assert m.undo()
    assert np.allclose(m.current.points[1], (0.5, 0.1), atol=0.01)


def test_move_and_square_constraint(editor):
    m = editor.mapping
    m.clear()
    editor.set_tool("rect")
    drag(editor, W(editor, 0.6, 0.2), W(editor, 0.7, 0.5), mods=Qt.KeyboardModifier.ShiftModifier)
    s = m.current
    cw, ch = m.canvas_size
    size_px = (s.points[2] - s.points[0]) * (cw, ch)
    assert abs(size_px[0] - size_px[1]) < 2, "shift should create a square in pixels"
    before = s.points.copy()
    c = s.center()
    drag(editor, W(editor, *c), W(editor, c[0] - 0.1, c[1] + 0.1))
    assert np.allclose(s.points - before, (-0.1, 0.1), atol=0.01)


def test_polygon_tool_and_vertex_insert(editor):
    m = editor.mapping
    m.clear()
    editor.set_tool("polygon")
    for p in ((0.2, 0.2), (0.4, 0.25), (0.35, 0.5), (0.15, 0.45)):
        click(editor, W(editor, *p))
    click(editor, W(editor, 0.2, 0.2))  # click first point closes
    assert len(m) == 1
    s = m.current
    assert s.kind == "polygon" and len(s.points) == 4
    # double-click the middle of the first edge inserts a vertex
    mid = (s.points[0] + s.points[1]) / 2
    _send(editor, QMouseEvent.Type.MouseButtonDblClick, W(editor, *mid))
    assert len(s.points) == 5


def test_ellipse_and_delete_duplicate_keys(editor):
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import QEvent
    m = editor.mapping
    m.clear()
    editor.set_tool("ellipse")
    drag(editor, W(editor, 0.3, 0.3), W(editor, 0.5, 0.5))
    assert m.current.kind == "ellipse"
    editor.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier))
    assert len(m) == 2
    editor.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
    assert len(m) == 1
    # warp mode: moving a warp corner of an ellipse leaves its shape untouched
    editor.set_warp_mode(True)
    s = m.current
    pts = s.points.copy()
    drag(editor, W(editor, *s.warp[0]), W(editor, s.warp[0][0] + 0.05, s.warp[0][1]))
    assert np.allclose(s.points, pts) and s.warp[0][0] > 0.3
    editor.set_warp_mode(False)
