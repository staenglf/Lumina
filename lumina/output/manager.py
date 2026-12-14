"""OutputManager: display detection and the projector window lifecycle.

The output canvas (mapping coordinate space) always has the native pixel
resolution of the selected display, independent of whether the window is
currently open, fullscreen or windowed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QObject, QRect, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QScreen

from lumina.output.config import OutputConfig
from lumina.render.views import OutputWindow

log = logging.getLogger(__name__)


@dataclass
class DisplayInfo:
    name: str
    label: str
    geometry: QRect
    pixel_size: tuple[int, int]
    refresh: float
    primary: bool

    def describe(self) -> str:
        w, h = self.pixel_size
        tag = " (primary)" if self.primary else ""
        return f"{self.label}{tag} — {w}×{h} @ {self.refresh:.0f} Hz"


def _display_info(screen: QScreen, index: int) -> DisplayInfo:
    dpr = screen.devicePixelRatio()
    geo = screen.geometry()
    label = screen.model().strip() or screen.manufacturer().strip() or f"Display {index + 1}"
    label = f"{index + 1}: {label}"
    return DisplayInfo(screen.name(), label, geo, (round(geo.width() * dpr), round(geo.height() * dpr)),
                       screen.refreshRate(), screen == QGuiApplication.primaryScreen())


class OutputManager(QObject):
    displays_changed = Signal()
    window_state_changed = Signal(bool)

    def __init__(self, config: OutputConfig, mapping, engine, parent=None):
        super().__init__(parent)
        self.config = config
        self.mapping = mapping
        self.engine = engine
        self._window: OutputWindow | None = None
        app = QGuiApplication.instance()
        app.screenAdded.connect(self._on_screens_changed)
        app.screenRemoved.connect(self._on_screens_changed)
        config.changed.connect(self._apply)
        self._apply()

    # --- displays ---------------------------------------------------------
    def displays(self) -> list[DisplayInfo]:
        return [_display_info(s, i) for i, s in enumerate(QGuiApplication.screens())]

    def target_screen(self) -> QScreen:
        screens = QGuiApplication.screens()
        for s in screens:
            if s.name() == self.config.screen_name:
                return s
        # auto: prefer a non-primary display (the projector)
        primary = QGuiApplication.primaryScreen()
        return next((s for s in screens if s != primary), primary)

    def target_info(self) -> DisplayInfo:
        screen = self.target_screen()
        return _display_info(screen, QGuiApplication.screens().index(screen))

    def _on_screens_changed(self, *_):
        log.info("Displays changed: %s", [d.describe() for d in self.displays()])
        self.displays_changed.emit()
        self._apply()

    # --- window -------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._window is not None and self._window.isVisible()

    def set_active(self, active: bool) -> None:
        self.config.update(active=active)

    def toggle(self) -> None:
        self.set_active(not self.config.active)

    def _apply(self) -> None:
        self.mapping.set_canvas_size(self.target_info().pixel_size)
        if self.config.active:
            self._open()
        else:
            self._close()

    def _open(self) -> None:
        screen = self.target_screen()
        if self._window is None:
            self._window = OutputWindow(self.engine, self.engine.output_texture)
            self._window.close_requested.connect(lambda: self.set_active(False))
            self._window.fullscreen_toggle_requested.connect(
                lambda: self.config.update(fullscreen=not self.config.fullscreen))
        win = self._window
        win.setScreen(screen)
        geo = screen.geometry()
        if self.config.fullscreen:
            win.setGeometry(geo)
            win.showFullScreen()
            win.setCursor(QCursor(Qt.CursorShape.BlankCursor))
        else:
            if win.windowState() & Qt.WindowState.WindowFullScreen or not win.isVisible():
                w, h = geo.width() // 2, geo.height() // 2
                win.showNormal()
                win.setGeometry(geo.x() + (geo.width() - w) // 2, geo.y() + (geo.height() - h) // 2, w, h)
            win.unsetCursor()
            win.show()
        self.window_state_changed.emit(True)

    def _close(self) -> None:
        if self._window is not None:
            win, self._window = self._window, None
            win.release()
            win.hide()
            win.destroy()
            win.deleteLater()
            self.window_state_changed.emit(False)

    def shutdown(self) -> None:
        self._close()
