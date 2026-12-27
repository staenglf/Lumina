"""Application bootstrap: OpenGL configuration, service wiring and main window."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QSurfaceFormat

from lumina import APP_NAME, ORG_NAME, __version__

log = logging.getLogger(__name__)


def configure_opengl() -> None:
    """Must run before the QApplication is created."""
    fmt = QSurfaceFormat()
    fmt.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setDepthBufferSize(0)
    fmt.setStencilBufferSize(8)
    # Main window views don't block on vsync; the projector window enables it itself.
    fmt.setSwapInterval(0)
    QSurfaceFormat.setDefaultFormat(fmt)
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    QCoreApplication.setOrganizationName(ORG_NAME)
    QCoreApplication.setApplicationName(APP_NAME)
    QCoreApplication.setApplicationVersion(__version__)


def init_effects() -> None:
    from lumina.core.paths import plugin_dirs
    from lumina.effects.builtin import register_builtin_effects
    from lumina.effects.plugins import load_plugins

    register_builtin_effects()
    load_plugins(plugin_dirs())


class Services:
    """Creates and owns the runtime engines for a session."""

    def __init__(self, session=None, audio: bool = True):
        from lumina.media.thumbnails import ThumbnailService
        from lumina.modulation.engine import ModulationEngine
        from lumina.playback.audio_engine import AudioEngine
        from lumina.playback.manager import PlaybackManager
        from lumina.render.engine import RenderEngine
        from lumina.session import Session

        self.session = session or Session()
        self.audio = AudioEngine() if audio else None
        self.playback = PlaybackManager(self.session, self.audio)
        self.engine = RenderEngine(self.session, self.playback)
        from lumina.audio.analyzer import AudioAnalyzer
        from lumina.control.manager import ControlManager
        self.analyzer = AudioAnalyzer(self.session.audio_settings, self.audio)
        self.modulation = ModulationEngine(self.session.modulation, self.session.clock, self.analyzer)
        self.engine.modulation = self.modulation
        self.control = ControlManager(self.session, self.modulation)
        from lumina.capture.recorder import RecordManager
        self.recorder = RecordManager(self.session, self.engine, self.audio)
        self.thumbnails = ThumbnailService()
        self.output = None  # OutputManager, created with the UI
        self.ndi = None     # NdiOutputManager

    def start(self) -> bool:
        from lumina.output.manager import OutputManager

        if self.audio:
            self.audio.start()
        if not self.engine.initialize():
            return False
        self.output = OutputManager(self.session.output, self.session.mapping, self.engine)
        from lumina.ndi.sender import NdiOutputManager
        self.ndi = NdiOutputManager(self.session.ndi, self.engine)
        self.ndi.apply()
        self.analyzer.apply()
        self.control.apply()
        return True

    def shutdown(self) -> None:
        self.recorder.shutdown()
        self.control.shutdown()
        self.analyzer.shutdown()
        if self.ndi is not None:
            self.ndi.shutdown()
        if self.output is not None:
            self.output.shutdown()
        self.engine.shutdown()
        self.playback.shutdown()
        from lumina.ai.matting import MATTING
        MATTING.shutdown()
        from lumina.inputs.live import HUB
        HUB.shutdown()
        if "lumina.inputs.camera" in sys.modules:       # let queued camera stops finish, end its thread
            sys.modules["lumina.inputs.camera"].shutdown_camera_thread()
        if self.audio:
            self.audio.shutdown()
        self.thumbnails.wait(3000)


def main(argv: list[str] | None = None) -> int:
    from lumina.core.logging_setup import setup_logging

    argv = sys.argv if argv is None else argv
    setup_logging()
    configure_opengl()

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(argv)
    from lumina.ui.theme import apply_theme
    apply_theme(app)
    init_effects()

    services = Services()
    services.session.presets.load_user_presets()
    if not services.start():
        QMessageBox.critical(None, APP_NAME, "OpenGL 3.3 is required but could not be initialized.\n"
                             "Please update your graphics driver.")
        return 1

    if "--selftest" in argv:
        from lumina.selftest import run_selftest
        idx = argv.index("--selftest")
        folder = argv[idx + 1] if len(argv) > idx + 1 else None
        code = run_selftest(app, services, folder)
        services.shutdown()
        return code

    from lumina.core.power import KEEP_AWAKE
    from lumina.project.autosave import AutosaveManager
    from lumina.ui.main_window import MainWindow

    window = MainWindow(services)
    window.show()
    if window.keep_awake_enabled():
        KEEP_AWAKE.enable(app)
    project = next((a for a in argv[1:] if a.lower().endswith(".lumina")), None)
    if project:
        window.open_project(project)
    elif window.restore_enabled() and "--no-restore" not in argv:
        window.restore_last_state()
    window.autosave = AutosaveManager(services.session, parent=window)
    code = app.exec()
    KEEP_AWAKE.disable()
    services.shutdown()
    return code
