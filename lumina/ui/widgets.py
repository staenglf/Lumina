"""Reusable compact controls in the style of pro VJ software."""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, QRectF, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import (QColorDialog, QDoubleSpinBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMenu, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from lumina.ui import theme
from lumina.ui.icons import icon


class UiClock(QObject):
    """One shared clock for periodic UI repaints (meters, beat lamps, live thumbnails).

    A window that contains QOpenGLWidgets is composited with OpenGL as a whole whenever
    any widget in it repaints. Independent QTimers would trigger several compositions per
    rendered frame; ticking from the engine's frame_rendered instead lets Qt coalesce all
    repaints with the video views into one pass. `tick(n)` fires at most `RATE` per second;
    a fallback timer keeps it going while the engine is not rendering.
    """

    RATE = 30.0
    tick = Signal(int)
    _instance: "UiClock | None" = None

    def __init__(self):
        super().__init__()
        self.count = 0
        self._last = 0.0
        self._last_frame = 0.0
        self._fallback = QTimer(self)
        self._fallback.setInterval(int(1000 / self.RATE))
        self._fallback.timeout.connect(self._on_fallback)
        self._fallback.start()

    @classmethod
    def instance(cls) -> "UiClock":
        if cls._instance is None:
            cls._instance = UiClock()
        return cls._instance

    def attach(self, engine) -> None:
        engine.frame_rendered.connect(self._on_frame)

    def _on_frame(self) -> None:
        now = time.perf_counter()
        self._last_frame = now
        self._emit(now)

    def _on_fallback(self) -> None:
        now = time.perf_counter()
        if now - self._last_frame > 0.2:
            self._emit(now)

    def _emit(self, now: float) -> None:
        if now - self._last < 1.0 / self.RATE - 0.004:
            return
        self._last = now
        self.count += 1
        self.tick.emit(self.count)


def ui_clock() -> UiClock:
    return UiClock.instance()


class ValueSlider(QWidget):
    """Compact horizontal slider with label and value printed inside the bar.

    Click/drag sets the value, Shift = fine adjustment, wheel steps, double-click opens an
    inline field to type the exact value (Enter = apply, Esc = cancel). Reset to default is in
    the right-click menu.
    """

    valueChanged = Signal(float)
    editingStarted = Signal()
    editingFinished = Signal()

    # Set by the main window: context_hook(menu, slider) adds "Modulate…", "MIDI Learn", ... for
    # sliders that carry a parameter `address` (see lumina/control/targets.py).
    context_hook = None
    modulation_check = None    # callable(address) -> bool: draw the "modulated" marker

    def __init__(self, label: str = "", minimum: float = 0.0, maximum: float = 1.0, value: float = 0.0,
                 default: float | None = None, decimals: int = 2, suffix: str = "", integer: bool = False,
                 display_scale: float = 1.0, parent=None):
        super().__init__(parent)
        self.label = label
        self.minimum, self.maximum = float(minimum), float(maximum)
        self.default = value if default is None else default
        self.decimals = 0 if integer else decimals
        self.suffix = suffix
        self.integer = integer
        self.display_scale = display_scale
        self._value = float(value)
        self._drag_x: float | None = None
        self._drag_value = 0.0
        self._press_value = self._value
        self._editor: QLineEdit | None = None
        self.address: str | None = None
        self.setMinimumHeight(20)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setFocusPolicy(Qt.FocusPolicy.WheelFocus)

    def sizeHint(self) -> QSize:
        return QSize(140, 20)

    def value(self) -> float:
        return self._value

    def setValue(self, v: float, emit: bool = False) -> None:
        v = min(max(float(v), self.minimum), self.maximum)
        if self.integer:
            v = float(round(v))
        if v != self._value:
            self._value = v
            self.update()
            if emit:
                self.valueChanged.emit(v)

    def _fraction(self) -> float:
        span = self.maximum - self.minimum
        return (self._value - self.minimum) / span if span > 0 else 0.0

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QColor(theme.BORDER))
        p.setBrush(QColor(theme.BG0))
        p.drawRoundedRect(r, 3, 3)
        fill = QRectF(r.x(), r.y(), r.width() * self._fraction(), r.height())
        col = QColor(theme.ACCENT_DIM if self.isEnabled() else theme.BG4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(fill, 3, 3)
        p.setPen(QColor(theme.TEXT if self.isEnabled() else theme.TEXT_FAINT))
        tr = r.adjusted(6, 0, -6, 0)
        if self.label:
            p.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.label)
        shown = self._value * self.display_scale
        text = f"{shown:.{self.decimals}f}{self.suffix}"
        p.drawText(tr, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, text)
        check = ValueSlider.modulation_check
        if self.address and check is not None and check(self.address):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.WARN))
            p.drawEllipse(QRectF(r.right() - 5, r.top() + 2, 4, 4))

    def _value_at(self, x: float) -> float:
        frac = min(max(x / max(self.width(), 1), 0.0), 1.0)
        return self.minimum + frac * (self.maximum - self.minimum)

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        menu.addAction("Enter value…", self.edit_value)
        menu.addAction("Reset to default", lambda: (self.setValue(self.default, emit=True), self.editingFinished.emit()))
        if self.address and ValueSlider.context_hook is not None:
            ValueSlider.context_hook(menu, self)
        menu.exec(e.globalPos())

    def edit_value(self):
        shown = self._value * self.display_scale
        lo, hi = self.minimum * self.display_scale, self.maximum * self.display_scale
        v, ok = QInputDialog.getDouble(self, self.label or "Value", self.label or "Value", shown, min(lo, hi),
                                       max(lo, hi), max(self.decimals, 0 if self.integer else 3))
        if ok:
            self.editingStarted.emit()
            self.setValue(v / self.display_scale if self.display_scale else v, emit=True)
            self.editingFinished.emit()

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_value = self._value
            self.editingStarted.emit()
            self._drag_x = e.position().x()
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._drag_value = self._value
            else:
                self.setValue(self._value_at(e.position().x()), emit=True)
                self._drag_value = self._value

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._drag_x is None:
            return
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            dx = e.position().x() - self._drag_x
            span = (self.maximum - self.minimum) / max(self.width(), 1) * 0.1
            self.setValue(self._drag_value + dx * span, emit=True)
        else:
            self.setValue(self._value_at(e.position().x()), emit=True)
            self._drag_value = self._value
            self._drag_x = e.position().x()

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._drag_x is not None:
            self._drag_x = None
            self.editingFinished.emit()

    def mouseDoubleClickEvent(self, e: QMouseEvent):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        # the first click of the double click jumped to the cursor: undo that, then type the value
        if self._value != self._press_value:
            self.setValue(self._press_value, emit=True)
        self._drag_x = None
        self.start_inline_edit()

    def _format_shown(self) -> str:
        shown = self._value * self.display_scale
        return f"{shown:.{max(self.decimals, 0)}f}"

    def start_inline_edit(self) -> QLineEdit:
        """Show a text field over the slider to type an exact value."""
        if self._editor is not None:
            return self._editor
        ed = QLineEdit(self)
        ed.setText(self._format_shown())
        ed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ed.setGeometry(self.rect())
        ed.setStyleSheet(f"QLineEdit {{ background: {theme.BG0}; border: 1px solid {theme.ACCENT}; "
                         f"border-radius: 3px; padding: 0 4px; }}")
        ed.selectAll()
        ed.returnPressed.connect(lambda: self._finish_inline_edit(True))
        ed.editingFinished.connect(lambda: self._finish_inline_edit(True))
        ed.installEventFilter(self)
        self._editor = ed
        ed.show()
        ed.setFocus(Qt.FocusReason.MouseFocusReason)
        return ed

    def _finish_inline_edit(self, apply: bool) -> None:
        ed = self._editor
        if ed is None:
            return
        self._editor = None
        text = ed.text().strip().replace(",", ".")
        ed.removeEventFilter(self)
        ed.hide()
        ed.deleteLater()
        if not apply:
            return
        for token in (self.suffix.strip(), "%", "°", "px", "×", "s"):
            if token and text.endswith(token):
                text = text[: -len(token)].strip()
        try:
            shown = float(text)
        except ValueError:
            return
        self.editingStarted.emit()
        self.setValue(shown / self.display_scale if self.display_scale else shown, emit=True)
        self.editingFinished.emit()

    def eventFilter(self, obj, event):
        if obj is self._editor and event.type() == event.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._finish_inline_edit(False)
            return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, e):
        if self._editor is not None:
            self._editor.setGeometry(self.rect())
        super().resizeEvent(e)

    def wheelEvent(self, e: QWheelEvent):
        steps = e.angleDelta().y() / 120
        span = self.maximum - self.minimum
        step = 1.0 if self.integer else span / (200 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 50)
        self.setValue(self._value + steps * step, emit=True)
        e.accept()


class NumericSlider(QWidget):
    """ValueSlider plus a numeric input field (spin box) for exact values."""

    valueChanged = Signal(float)

    def __init__(self, label, minimum, maximum, value, default=None, decimals=2, suffix="", display_scale=1.0,
                 parent=None):
        super().__init__(parent)
        self.slider = ValueSlider(label, minimum, maximum, value, default, decimals, suffix, False, display_scale)
        self.spin = QDoubleSpinBox()
        self.spin.setDecimals(decimals)
        self.spin.setRange(minimum * display_scale, maximum * display_scale)
        self.spin.setSingleStep(10 ** -decimals if decimals else 1)
        self.spin.setValue(value * display_scale)
        self.spin.setFixedWidth(62)
        self.spin.setKeyboardTracking(False)
        self.spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self.display_scale = display_scale
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)
        self.slider.valueChanged.connect(self._from_slider)
        self.spin.valueChanged.connect(self._from_spin)

    @property
    def address(self):
        return self.slider.address

    @address.setter
    def address(self, value):
        self.slider.address = value

    def set_display_scale(self, k: float) -> None:
        self.display_scale = k
        self.slider.display_scale = k
        self.spin.blockSignals(True)
        self.spin.setRange(self.slider.minimum * k, self.slider.maximum * k)
        self.spin.setValue(self.slider.value() * k)
        self.spin.blockSignals(False)
        self.slider.update()

    def _from_slider(self, v):
        self.spin.blockSignals(True)
        self.spin.setValue(v * self.display_scale)
        self.spin.blockSignals(False)
        self.valueChanged.emit(v)

    def _from_spin(self, shown):
        v = shown / self.display_scale if self.display_scale else shown
        self.slider.setValue(v)
        self.valueChanged.emit(self.slider.value())

    def value(self) -> float:
        return self.slider.value()

    def setValue(self, v: float) -> None:
        self.slider.setValue(v)
        self.spin.blockSignals(True)
        self.spin.setValue(self.slider.value() * self.display_scale)
        self.spin.blockSignals(False)

    def set_value(self, v: float) -> None:
        self.setValue(v)


class PositionBar(QWidget):
    """Thin playback position bar; click/drag to seek."""

    seekRequested = Signal(float)  # fraction 0..1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fraction = 0.0
        self._active = False
        self.setFixedHeight(6)
        self.setMinimumWidth(70)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_fraction(self, f: float, active: bool = True) -> None:
        f = min(max(f, 0.0), 1.0)
        if abs(f - self._fraction) > 1e-4 or active != self._active:
            self._fraction, self._active = f, active
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor(theme.BG0))
        if self._active:
            p.fillRect(QRectF(0, 0, r.width() * self._fraction, r.height()), QColor(theme.ACCENT))

    def _emit(self, x: float):
        self.seekRequested.emit(min(max(x / max(self.width(), 1), 0.0), 1.0))

    def mousePressEvent(self, e):
        self._emit(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._emit(e.position().x())


class ColorButton(QPushButton):
    colorChanged = Signal(tuple)

    def __init__(self, rgb=(1.0, 1.0, 1.0), parent=None):
        super().__init__(parent)
        self._rgb = tuple(rgb)
        self.setFixedHeight(20)
        self.clicked.connect(self._pick)
        self._refresh()

    def rgb(self) -> tuple:
        return self._rgb

    def set_rgb(self, rgb) -> None:
        self._rgb = tuple(rgb)
        self._refresh()

    def _refresh(self):
        c = QColor.fromRgbF(*self._rgb)
        self.setStyleSheet(f"background: {c.name()}; border: 1px solid {theme.BORDER}; border-radius: 3px;")
        self.setToolTip(c.name())

    def _pick(self):
        c = QColorDialog.getColor(QColor.fromRgbF(*self._rgb), self, "Choose color")
        if c.isValid():
            self._rgb = (c.redF(), c.greenF(), c.blueF())
            self._refresh()
            self.colorChanged.emit(self._rgb)


def tool_button(icon_name: str, tooltip: str, checkable: bool = False, size: int = 22,
                color: str = theme.TEXT) -> QToolButton:
    b = QToolButton()
    b.setIcon(icon(icon_name, color))
    b.setToolTip(tooltip)
    b.setCheckable(checkable)
    b.setFixedSize(size, size)
    b.setIconSize(QSize(size - 8, size - 8))
    b.setAutoRaise(False)
    return b


def section_label(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setObjectName("section")
    return lbl


class CollapsibleSection(QWidget):
    """Section header with an arrow that folds its content away. The expanded state is remembered
    per `key` (QSettings), so the inspector keeps the user's layout between sessions."""

    toggled = Signal(bool)

    def __init__(self, title: str, key: str = "", expanded: bool = True, parent=None):
        super().__init__(parent)
        self.key = key
        if key:
            stored = QSettings().value(f"ui/sections/{key}")
            if stored is not None:
                expanded = str(stored).lower() in ("true", "1")
        self.header = QToolButton()
        self.header.setText(title.upper())
        self.header.setCheckable(True)
        self.header.setChecked(expanded)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setStyleSheet(
            f"QToolButton {{ border: none; background: transparent; color: {theme.TEXT_DIM}; font-size: 8pt; "
            f"font-weight: 600; letter-spacing: 1px; text-align: left; padding: 2px 0; }} "
            f"QToolButton:hover {{ color: {theme.TEXT}; }} "
            f"QToolButton:checked {{ background: transparent; color: {theme.TEXT_DIM}; border: none; }}")
        self.header.toggled.connect(self.set_expanded)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 2, 0, 0)
        self.body_layout.setSpacing(6)
        self.body.setVisible(expanded)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self.header)
        lay.addWidget(hline())
        lay.addWidget(self.body)

    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        if self.header.isChecked() != expanded:
            self.header.setChecked(expanded)     # re-enters via toggled
            return
        self.header.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.body.setVisible(expanded)
        if self.key:
            QSettings().setValue(f"ui/sections/{self.key}", expanded)
        self.toggled.emit(expanded)

    def add_widget(self, w: QWidget, stretch: int = 0) -> QWidget:
        self.body_layout.addWidget(w, stretch)
        return w

    def add_layout(self, layout) -> None:
        self.body_layout.addLayout(layout)


def hline() -> QFrame:
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background: {theme.BORDER};")
    return f


class Toolbar(QFrame):
    """Horizontal bar of buttons at the top of a panel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("toolbar")
        self.layout_ = QHBoxLayout(self)
        self.layout_.setContentsMargins(6, 4, 6, 4)
        self.layout_.setSpacing(4)

    def add(self, w: QWidget, stretch: int = 0) -> QWidget:
        self.layout_.addWidget(w, stretch)
        return w

    def add_stretch(self) -> None:
        self.layout_.addStretch(1)
