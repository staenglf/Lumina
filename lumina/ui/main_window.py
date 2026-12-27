"""Main window: dockable panels around a central Composition / Mapping workspace."""

from __future__ import annotations

import logging
import os
import sys
import time

from PySide6.QtCore import QByteArray, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QDockWidget, QFileDialog, QInputDialog, QLabel, QMainWindow,
                               QMessageBox, QScrollArea, QTabWidget, QToolBar, QVBoxLayout, QWidget)

from lumina import APP_NAME, __version__
from lumina.project.io import PROJECT_EXT, ProjectError, load_project, save_project
from lumina.control.targets import resolve
from lumina.ui.clip_grid import ClipGridPanel
from lumina.ui.control_panels import (AudioPanel, ControlPanel, ModulationDialog, ModulationPanel, NdiPanel,
                                      RecordPanel, TransportBar)
from lumina.ui import theme
from lumina.ui.icons import app_icon
from lumina.ui.inspector_panel import InspectorPanel
from lumina.ui.library_panel import LibraryPanel
from lumina.ui.mapping_workspace import MappingWorkspace
from lumina.ui.output_panel import OutputPanel
from lumina.ui.preview_panel import PreviewPanel
from lumina.ui.transform_view import ClipTransformView
from lumina.ui.widgets import Toolbar, ValueSlider, ui_clock

log = logging.getLogger(__name__)
MAX_RECENT = 8
LAYOUT_VERSION = 3          # v3: clip grid, control docks (older saved layouts are ignored)


class CompositionView(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.view = ClipTransformView(services, services.engine.composition_texture)
        self.view.margin = 10
        self.info = QLabel()
        self.info.setObjectName("dim")
        tb = Toolbar()
        tb.add(QLabel("Composition"))
        from PySide6.QtWidgets import QCheckBox
        gizmo = QCheckBox("Transform handles")
        gizmo.setChecked(True)
        gizmo.setToolTip("Move / scale / rotate the selected clip with the mouse (arrow keys nudge)")
        gizmo.toggled.connect(self._toggle_gizmo)
        tb.add(gizmo)
        tb.add_stretch()
        tb.add(self.info)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.view, 1)
        session = services.session
        session.composition_changed.connect(lambda: self._info(session))
        self._info(session)

    def _toggle_gizmo(self, on):
        self.view.gizmo = on
        self.view.overlay.update()

    def _info(self, session):
        w, h = session.composition_size
        self.info.setText(f"{w}×{h}")


def _inside_app_folder(path: str) -> bool:
    """True for paths inside the installed program folder (next to Lumina.exe)."""
    if not getattr(sys, "frozen", False):
        return False
    app_dir = os.path.normcase(os.path.abspath(os.path.dirname(sys.executable)))
    target = os.path.normcase(os.path.abspath(path))
    return target == app_dir or target.startswith(app_dir + os.sep)


class MainWindow(QMainWindow):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.settings = QSettings()
        self.setWindowIcon(app_icon())
        self.setDockOptions(QMainWindow.DockOption.AnimatedDocks | QMainWindow.DockOption.AllowTabbedDocks
                            | QMainWindow.DockOption.AllowNestedDocks)
        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)

        # --- central workspace
        self.composition = CompositionView(services)
        self.mapping = MappingWorkspace(services)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.composition, "Composition")
        self.tabs.addTab(self.mapping, "Mapping")
        self.setCentralWidget(self.tabs)

        # --- panels
        self.library = LibraryPanel(self.session.media, services.thumbnails)
        self.preview = PreviewPanel(services)
        self.grid = ClipGridPanel(services)
        self.layers = self.grid          # compat: older code/tools refer to window.layers
        self.inspector = InspectorPanel(services)
        self.output_panel = OutputPanel(services)
        self.docks: dict[str, QDockWidget] = {}
        output_scroll = QScrollArea()
        output_scroll.setWidgetResizable(True)
        output_scroll.setWidget(self.output_panel)
        self._add_dock("library", "Media Library", self.library, Qt.DockWidgetArea.LeftDockWidgetArea)
        self._add_dock("preview", "Preview", self.preview, Qt.DockWidgetArea.RightDockWidgetArea)
        self._add_dock("inspector", "Clip & Effects", self.inspector, Qt.DockWidgetArea.RightDockWidgetArea)
        self._add_dock("output", "Output", output_scroll, Qt.DockWidgetArea.RightDockWidgetArea)
        self._add_dock("ndi", "NDI", NdiPanel(services), Qt.DockWidgetArea.RightDockWidgetArea)
        self._add_dock("record", "Record", RecordPanel(services), Qt.DockWidgetArea.RightDockWidgetArea)
        for key in ("output", "ndi", "record"):
            self.tabifyDockWidget(self.docks["inspector"], self.docks[key])
        self.docks["inspector"].raise_()
        self._add_dock("grid", "Clips", self.grid, Qt.DockWidgetArea.BottomDockWidgetArea)
        self._add_dock("audio", "Audio Analysis", AudioPanel(services), Qt.DockWidgetArea.BottomDockWidgetArea)
        self._add_dock("control", "MIDI / OSC", ControlPanel(services), Qt.DockWidgetArea.BottomDockWidgetArea)
        self._add_dock("modulation", "Modulation", ModulationPanel(services), Qt.DockWidgetArea.BottomDockWidgetArea)
        self.splitDockWidget(self.docks["grid"], self.docks["audio"], Qt.Orientation.Horizontal)
        for key in ("control", "modulation"):
            self.tabifyDockWidget(self.docks["audio"], self.docks[key])
        self.docks["audio"].raise_()
        self.transport = TransportBar(services)
        bar = QToolBar("Tempo & Crossfader")
        bar.setObjectName("toolbar_transport")
        bar.setMovable(False)
        bar.addWidget(self.transport)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, bar)
        self._default_state = None

        # --- parameter context menus (modulation, MIDI/OSC learn) on every slider with an address
        ValueSlider.context_hook = self._param_menu
        ValueSlider.modulation_check = self._is_controlled
        self.session.modulation.changed.connect(self._repaint_sliders)
        self.session.control.mappings_changed.connect(self._repaint_sliders)
        services.control.learn_changed.connect(self._on_learn_changed)
        services.control.learned.connect(self._on_learned)

        # --- wiring between panels
        self.library.media_selected.connect(self.preview.show_media)
        self.library.media_activated.connect(self.load_media_into_layer)
        self.library.add_as_layer.connect(self.grid.add_layers_for_media)
        self.library.assign_to_surface.connect(self._assign_to_current_surface)
        self.session.modified_changed.connect(lambda _: self._update_title())
        self.session.path_changed.connect(lambda _: self._update_title())
        services.engine.error.connect(lambda msg: self.statusBar().showMessage(msg, 6000))
        from lumina.inputs.gopro import EVENTS as GOPRO_EVENTS
        self._gopro_states: dict[str, str] = {}
        GOPRO_EVENTS.changed.connect(self._on_gopro_status)
        from lumina.inputs.camera import EVENTS as CAMERA_EVENTS
        CAMERA_EVENTS.changed.connect(self._on_camera_status)
        if services.audio is not None:
            services.audio.status_changed.connect(self._on_audio_status)
        ui_clock().attach(services.engine)      # periodic UI repaints in step with rendered frames
        services.playback.source_error.connect(
            lambda uid, msg: self.statusBar().showMessage(f"Cannot play media: {msg}", 6000))

        self._build_menus()
        self._build_status()
        self._restore_layout()
        self._update_title()

    # --- layout ------------------------------------------------------------
    def _add_dock(self, key, title, widget, area):
        dock = QDockWidget(title, self)
        dock.setObjectName(f"dock_{key}")
        dock.setWidget(widget)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable
                         | QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(area, dock)
        self.docks[key] = dock
        return dock

    def _apply_default_layout(self):
        self.resize(1600, 960)
        self.resizeDocks([self.docks["library"], self.docks["preview"]], [250, 430], Qt.Orientation.Horizontal)
        self.resizeDocks([self.docks["grid"]], [300], Qt.Orientation.Vertical)
        self.resizeDocks([self.docks["grid"], self.docks["audio"]], [1100, 340], Qt.Orientation.Horizontal)
        self.resizeDocks([self.docks["preview"], self.docks["inspector"]], [240, 520], Qt.Orientation.Vertical)

    def _restore_layout(self):
        self._apply_default_layout()
        self._default_state = self.saveState(LAYOUT_VERSION)
        geo = self.settings.value("window/geometry")
        state = self.settings.value("window/state")
        if isinstance(geo, QByteArray):
            self.restoreGeometry(geo)
        if isinstance(state, QByteArray):
            self.restoreState(state, LAYOUT_VERSION)

    def reset_layout(self):
        for dock in self.docks.values():
            dock.setFloating(False)
            dock.show()
        if self._default_state is not None:
            self.restoreState(self._default_state, LAYOUT_VERSION)

    # --- menus -------------------------------------------------------------
    def _action(self, menu, text, slot, shortcut=None, tip=None):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        if tip:
            act.setStatusTip(tip)
        act.triggered.connect(slot)
        menu.addAction(act)
        return act

    def _build_menus(self):
        mb = self.menuBar()
        f = mb.addMenu("&File")
        self._action(f, "&New Project", self.new_project, QKeySequence.StandardKey.New)
        self._action(f, "&Open Project…", self.open_project_dialog, QKeySequence.StandardKey.Open)
        self.recent_menu = f.addMenu("Open &Recent")
        f.addSeparator()
        self._action(f, "&Save", self.save_project, QKeySequence.StandardKey.Save)
        self._action(f, "Save &As…", self.save_project_as, "Ctrl+Shift+S")
        f.addSeparator()
        self._action(f, "&Import Media…", self.library.import_dialog, "Ctrl+I")
        f.addSeparator()
        self._action(f, "E&xit", self.close, "Ctrl+Q")
        self._refresh_recent()

        e = mb.addMenu("&Edit")
        self._action(e, "Undo Mapping Change", self.session.mapping.undo, "Ctrl+Z")
        self._action(e, "Redo Mapping Change", self.session.mapping.redo, "Ctrl+Y")

        e.addSeparator()
        self._action(e, "Flash Safety Limit…", self._strobe_limit,
                     tip="Maximum flashes per second (Strobe effect and flash guard; photosensitivity safety)")
        guard = self._action(e, "Flash Guard (whole picture)", self._toggle_flash_guard,
                             tip="Limits rapid brightness changes of the composition / output to the flash "
                                 "safety limit (max. 3 per second), whatever causes them")
        guard.setCheckable(True)
        guard.setChecked(self.session.flash_guard)
        self.flash_guard_action = guard
        e.addSeparator()
        awake = self._action(e, "Prevent Display Sleep", self._toggle_keep_awake,
                             tip="No monitor standby, sleep or screen saver while Lumina runs")
        awake.setCheckable(True)
        awake.setChecked(self.keep_awake_enabled())
        restore = self._action(e, "Restore Last State on Startup", self._toggle_restore,
                               tip="After a restart, crash or power cut Lumina opens the show exactly as it was")
        restore.setCheckable(True)
        restore.setChecked(self.restore_enabled())

        deck = self.session.layers
        l = mb.addMenu("&Layer")
        self._action(l, "Add Empty Layer", lambda: deck.add_layer(), "Ctrl+L")
        self._action(l, "Add Column", lambda: deck.add_column())
        self._action(l, "Play / Pause Selected Layer", self.toggle_current_layer)
        self._action(l, "Restart All Layers (Sync)", self.services.playback.restart_all, "Ctrl+R")
        self._action(l, "Clear All Layers", deck.clear_all, "Ctrl+Backspace")
        self._action(l, "Remove Selected Layer", self._remove_current_layer)
        l.addSeparator()
        for i in range(9):
            self._action(l, f"Launch Column {i + 1}", lambda _=False, i=i: deck.launch_column(i)
                         if i < len(deck.columns) else None, f"Ctrl+{i + 1}")
        l.addSeparator()
        self._action(l, "Tap Tempo", lambda: self.session.clock.tap(), "Ctrl+Space")
        self._action(l, "Resync Beat", lambda: self.session.clock.resync(), "Ctrl+Shift+Space")

        o = mb.addMenu("&Output")
        self._action(o, "Open / Close Output", self.services.output.toggle, "Ctrl+Shift+O")
        self._action(o, "Toggle Output Fullscreen",
                     lambda: self.session.output.update(fullscreen=not self.session.output.fullscreen), "Ctrl+Shift+F")
        self._action(o, "Toggle Mapping", lambda: self.session.mapping.set_enabled(not self.session.mapping.enabled),
                     "Ctrl+M")
        self._action(o, "Toggle Test Pattern",
                     lambda: self.session.mapping.set_test_pattern(not self.session.mapping.test_pattern), "Ctrl+T")

        v = mb.addMenu("&View")
        self._action(v, "Composition", lambda: self.tabs.setCurrentIndex(0), "F1")
        self._action(v, "Mapping Editor", lambda: self.tabs.setCurrentIndex(1), "F2")
        v.addSeparator()
        for dock in self.docks.values():
            v.addAction(dock.toggleViewAction())
        v.addSeparator()
        self._action(v, "Reset Panel Layout", self.reset_layout)

        h = mb.addMenu("&Help")
        self._action(h, "Keyboard Shortcuts", self._show_shortcuts)
        self._action(h, f"About {APP_NAME}", self._about)

        space = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        space.setContext(Qt.ShortcutContext.WindowShortcut)
        space.activated.connect(self._space)
        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WindowShortcut)
        esc.activated.connect(self.services.control.cancel_learn)

    # --- parameter context menu -------------------------------------------------
    def _is_controlled(self, address: str) -> bool:
        return bool(self.session.modulation.for_target(address) or self.session.control.for_target(address))

    def _repaint_sliders(self):
        for w in self.findChildren(ValueSlider):
            if w.address:
                w.update()

    def _param_menu(self, menu, widget):
        address = widget.address
        target = resolve(self.session, address)
        if target is None:
            return
        menu.addSeparator()
        n_mod = len(self.session.modulation.for_target(address))
        menu.addAction(f"Modulate…{f'  ({n_mod})' if n_mod else ''}",
                       lambda: ModulationDialog(self.services, address, self).exec())
        menu.addAction("MIDI / OSC Learn", lambda: self.services.control.start_learn(address))
        maps = self.session.control.for_target(address)
        if maps:
            menu.addAction(f"Remove MIDI / OSC mapping ({len(maps)})",
                           lambda: [self.session.control.remove_mapping(m.uid) for m in maps])
        menu.addAction("Copy OSC command", lambda: QApplication.clipboard().setText(
            f"/lumina/param \"{address}\" <0..1>"))

    def _on_learn_changed(self, address: str):
        if address:
            t = resolve(self.session, address)
            self.statusBar().showMessage(f"MIDI / OSC Learn: move a control or send an OSC message for "
                                         f"“{t.label if t else address}” — Esc cancels")
        else:
            self.statusBar().clearMessage()

    def _on_learned(self, mapping):
        from lumina.control.manager import describe_key
        t = resolve(self.session, mapping.target)
        self.statusBar().showMessage(f"Mapped {describe_key(mapping.source, mapping.key)} → "
                                     f"{t.label if t else mapping.target}", 5000)
        self._repaint_sliders()

    def _strobe_limit(self):
        v, ok = QInputDialog.getDouble(
            self, "Flash safety limit",
            "Maximum flashes per second (Strobe effect and flash guard).\nWCAG recommends at most 3 flashes "
            "per second for audiences;\nfaster flashing can trigger seizures in people with photosensitive "
            "epilepsy.\nThe flash guard never allows more than 3.",
            self.session.strobe_limit_hz, 0.5, 25.0, 1)
        if ok:
            self.session.strobe_limit_hz = v
            self.session._dirty()

    def _toggle_flash_guard(self, checked: bool):
        if not checked:
            answer = QMessageBox.warning(
                self, "Flash guard", "Without the flash guard, flashing content (modulated opacity, "
                "flicker effects, fast cuts, flashing videos) reaches the audience unlimited.\n\n"
                "Only switch it off when no audience can see the output.", QMessageBox.StandardButton.Ok
                | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Ok:
                self.flash_guard_action.setChecked(True)
                return
        self.session.flash_guard = checked
        self.session._dirty()

    def keep_awake_enabled(self) -> bool:
        return str(self.settings.value("show/keep_awake", "true")).lower() == "true"

    def restore_enabled(self) -> bool:
        return str(self.settings.value("show/restore_last_state", "true")).lower() == "true"

    def _toggle_keep_awake(self, checked: bool):
        from lumina.core.power import KEEP_AWAKE
        self.settings.setValue("show/keep_awake", "true" if checked else "false")
        KEEP_AWAKE.enable(QApplication.instance()) if checked else KEEP_AWAKE.disable()

    def _toggle_restore(self, checked: bool):
        self.settings.setValue("show/restore_last_state", "true" if checked else "false")

    def restore_last_state(self) -> bool:
        """Reopen the show as it was when Lumina last ran (no dialogs: an unattended restart must not block)."""
        from lumina.project.autosave import restore_state, state_path
        if not state_path().exists():
            return False
        try:
            warnings, meta = restore_state(self.session)
        except ProjectError as exc:
            log.warning("Could not restore the last state: %s", exc)
            self.statusBar().showMessage(f"Could not restore the last state: {exc}", 8000)
            return False
        if len(QGuiApplication.screens()) < 2 and self.session.output.active:
            modified = self.session.modified
            self.session.output.update(active=False)     # never auto-cover the only screen
            self.session.set_modified(modified)
        when = time.strftime("%H:%M", time.localtime(meta.get("saved_at", time.time())))
        how = "after an unexpected end" if not meta.get("clean_exit") else f"from {when}"
        for w in warnings:
            log.warning("Restore: %s", w)
        self.statusBar().showMessage(f"Restored the last state {how}"
                                     + (f" · {len(warnings)} warning(s), see log" if warnings else ""), 10000)
        log.info("Restored the last state %s (project %s)", how, self.session.path or "untitled")
        return True

    def _space(self):
        # inside the mapping editor Space is not needed; in text fields Qt routes it to the field
        self.toggle_current_layer()

    def _build_status(self):
        self.stats = QLabel()
        self.stats.setObjectName("dim")
        self.statusBar().addPermanentWidget(self.stats)
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(500)
        self._stats_timer.timeout.connect(self._update_stats)
        self._stats_timer.start()

    def _update_stats(self):
        from lumina.core import sysinfo
        from lumina.render.gl import LIVE
        eng = self.services.engine
        playing = sum(1 for l in self.session.layers if l.playing and l.media_id)
        out = "open" if self.services.output.is_open else "closed"
        rec = self.services.recorder
        rec_text = f" · ● REC {rec.elapsed():.0f}s" if rec.state == "recording" else \
            (" · REC paused" if rec.state == "paused" else "")
        mem = sysinfo.memory_mb()
        self._mem_start = getattr(self, "_mem_start", None) or mem
        guard = " · ⚡ flash guard" if eng.flash_guard_active else ""
        target = eng.fps_limit
        slow = eng.fps < 0.85 * target
        text = (f"{eng.fps:4.0f} fps · render {eng.frame_ms:4.1f} ms · RAM {mem:,.0f} MB{guard} · "
                f"{len(self.session.layers)} layers ({playing} playing) · "
                f"{len(self.session.mapping)} surfaces · output {out}{rec_text}   ").replace(",", ".")
        if text != self.stats.text():
            self.stats.setText(text)
        color = theme.DANGER if slow else (theme.WARN if guard else "")
        style = f"color: {color};" if color else ""
        if style != self.stats.styleSheet():
            self.stats.setStyleSheet(style)
        audio = self.services.audio
        autosave = getattr(self, "autosave", None)
        self.stats.setToolTip(
            f"Rendering: {eng.fps:.1f} fps (target {target:.0f}), "
            f"{eng.frame_ms:.2f} ms per frame\n"
            f"Memory: {mem:,.0f} MB working set, {sysinfo.private_mb():,.0f} MB committed, "
            f"peak {sysinfo.peak_memory_mb():,.0f} MB, since start {mem - self._mem_start:+,.0f} MB\n"
            f"GPU objects: {LIVE['textures']} textures, {LIVE['framebuffers']} framebuffers\n"
            f"Threads {sysinfo.thread_count()}, handles {sysinfo.handle_count()}\n"
            f"Audio: {audio.status if audio else 'off'}"
            + (f" ({audio.reconnects} reconnects)" if audio and audio.reconnects else "") + "\n"
            f"Flash guard: {'on' if self.session.flash_guard else 'OFF'}"
            + (", limiting now" if guard else "") + "\n"
            f"Autosave: {autosave.writes if autosave else 0} writes"
            + (f" – {autosave.last_error}" if autosave and autosave.last_error else ""))

    def _update_title(self):
        name = os.path.basename(self.session.path) if self.session.path else "Untitled"
        star = "*" if self.session.modified else ""
        self.setWindowTitle(f"{name}{star} — {APP_NAME}")

    def _show_shortcuts(self):
        QMessageBox.information(self, "Keyboard shortcuts", (
            "Space\tPlay / pause selected layer\nCtrl+I\tImport media\nCtrl+L\tAdd layer\n"
            "Ctrl+1..9\tLaunch column\nCtrl+Backspace\tClear all layers\nCtrl+Space\tTap tempo\n"
            "Ctrl+Shift+Space\tResync beat\nEsc\tCancel MIDI / OSC learn\n\nClip grid:\n"
            "Click\tLaunch clip (Ctrl+click: select only)\nDrag\tMove clip (Ctrl: copy)\n"
            "Ctrl+C / Ctrl+V / Ctrl+D / Del\tCopy, paste, duplicate, delete clip\n"
            "Click column header\tLaunch column\n\nComposition:\n"
            "Drag clip / handles\tMove, scale, rotate (Shift: lock / 15°)\nArrows\tNudge clip\n\n"
            "Ctrl+R\tRestart all layers in sync\nCtrl+Shift+O\tOpen / close output\n"
            "Ctrl+Shift+F\tOutput fullscreen\nCtrl+M\tMapping on/off\nCtrl+T\tTest pattern\n"
            "F1 / F2\tComposition / Mapping\n\nMapping editor:\n"
            "V R E P\tSelect, Rectangle, Ellipse, Polygon\nW\tPerspective warp handles\n"
            "Shift\tSquare/circle, axis lock, uniform scale, 15° rotation\n"
            "Double-click edge\tInsert vertex\nDel\tDelete surface\nCtrl+D\tDuplicate\n"
            "Arrows\tNudge (Shift = 10 px)\nCtrl+Z / Ctrl+Y\tUndo / redo\n\nOutput window:\n"
            "Esc\tClose output\nF / double-click\tToggle fullscreen"))

    def _about(self):
        QMessageBox.about(self, APP_NAME, f"<b>{APP_NAME}</b> {__version__}<br>Real-time video mixer and "
                          "projection mapping.<br><br>PySide6 · OpenGL 3.3 · FFmpeg (PyAV)")

    # --- layer helpers -------------------------------------------------------
    def load_media_into_layer(self, media_id: str):
        """Library double-click: new clip in the selected layer (next free cell), launched."""
        self.grid.load_media(media_id)
        self.preview.show_selection()

    def toggle_current_layer(self):
        layer = self.session.layers.current
        if layer is not None:
            layer.set("playing", not layer.playing)

    def _remove_current_layer(self):
        layer = self.session.layers.current
        if layer is not None:
            self.session.layers.remove(layer.uid)

    def _assign_to_current_surface(self, media_id: str):
        surface = self.session.mapping.current
        if surface is None:
            QMessageBox.information(self, "Assign media", "Select a surface in the mapping editor first.")
            return
        self.mapping.assign_media(surface.uid, media_id)

    # --- project handling ------------------------------------------------------
    def _confirm_discard(self) -> bool:
        if not self.session.modified:
            return True
        r = QMessageBox.question(self, APP_NAME, "Save changes to the current project?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                                 | QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save_project()
        return r == QMessageBox.StandardButton.Discard

    def new_project(self):
        if self._confirm_discard():
            self.session.output.update(active=False)
            self.session.clear()

    def open_project_dialog(self):
        if not self._confirm_discard():
            return
        start = os.path.dirname(self.session.path) if self.session.path else self._project_dir()
        path, _ = QFileDialog.getOpenFileName(self, "Open project", start, f"Lumina project (*{PROJECT_EXT})")
        if path:
            self.open_project(path, confirm=False)

    def open_project(self, path: str, confirm: bool = True):
        if confirm and not self._confirm_discard():
            return
        try:
            warnings = load_project(self.session, path)
        except ProjectError as exc:
            QMessageBox.critical(self, "Open project", str(exc))
            return
        # never auto-cover the only screen with a fullscreen output
        if len(QGuiApplication.screens()) < 2 and self.session.output.active:
            self.session.output.update(active=False)
            self.session.set_modified(False)
        self._add_recent(path)
        self.settings.setValue("dirs/project", os.path.dirname(path))
        if warnings:
            QMessageBox.warning(self, "Open project", "\n".join(warnings[:20]))
        self.statusBar().showMessage(f"Opened {path}", 4000)

    def save_project(self) -> bool:
        if not self.session.path:
            return self.save_project_as()
        return self._save(self.session.path)

    def save_project_as(self) -> bool:
        start = self.session.path
        if not start or _inside_app_folder(start):
            start = os.path.join(self._project_dir(), os.path.basename(start or f"Untitled{PROJECT_EXT}"))
        path, _ = QFileDialog.getSaveFileName(self, "Save project", start, f"Lumina project (*{PROJECT_EXT})")
        if path and _inside_app_folder(path) and QMessageBox.question(
                self, "Save project",
                "This is Lumina's program folder. It is replaced when Lumina is updated or rebuilt, and the "
                "project would be lost.\n\nSave here anyway?") != QMessageBox.StandardButton.Yes:
            return False
        return self._save(path) if path else False

    def _on_gopro_status(self, key: str) -> None:
        """Status bar note when a GoPro goes live / loses its signal (not for every fps update)."""
        from lumina.inputs.live import HUB
        cap = HUB.capture(key)
        if cap is None or self._gopro_states.get(key) == cap.state:
            return
        self._gopro_states[key] = cap.state
        self.statusBar().showMessage(f"GoPro: {cap.status_text()}", 8000)

    def _on_camera_status(self, key: str) -> None:
        """Status bar note when a camera is lost / back (reconnects happen automatically)."""
        from lumina.inputs.live import HUB
        cap = HUB.capture(key)
        if cap is None or self._gopro_states.get(key) == cap.state:
            return
        first = key not in self._gopro_states
        self._gopro_states[key] = cap.state
        if first and cap.state == "live":
            return
        self.statusBar().showMessage(f"Camera {cap.name or ''}: {cap.status_text()}", 10000)

    def _on_audio_status(self, text: str) -> None:
        if "reconnect" in text or "retry" in text or self.services.audio.reconnects:
            self.statusBar().showMessage(f"Audio {text}", 10000)

    def _project_dir(self) -> str:
        """Last project folder, unless that is the program folder (replaced by updates/builds)."""
        stored = str(self.settings.value("dirs/project", "") or "")
        if stored and os.path.isdir(stored) and not _inside_app_folder(stored):
            return stored
        folder = os.path.join(os.path.expanduser("~"), "Documents", "Lumina Projekte")
        os.makedirs(folder, exist_ok=True)
        return folder

    def _save(self, path: str) -> bool:
        try:
            save_project(self.session, path)
        except OSError as exc:
            QMessageBox.critical(self, "Save project", f"Could not save:\n{exc}")
            return False
        self._add_recent(self.session.path)
        self.statusBar().showMessage(f"Saved {self.session.path}", 4000)
        return True

    def _recent(self) -> list[str]:
        value = self.settings.value("recent", [])
        return [value] if isinstance(value, str) else list(value or [])

    def _add_recent(self, path: str):
        items = [p for p in self._recent() if os.path.normcase(p) != os.path.normcase(path)]
        self.settings.setValue("recent", [path] + items[:MAX_RECENT - 1])
        self._refresh_recent()

    def _refresh_recent(self):
        self.recent_menu.clear()
        recent = [p for p in self._recent() if os.path.exists(p)]
        for p in recent:
            self.recent_menu.addAction(os.path.basename(p), lambda p=p: self.open_project(p))
        self.recent_menu.setEnabled(bool(recent))

    # --- shutdown --------------------------------------------------------------------
    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/state", self.saveState(LAYOUT_VERSION))
        self.services.recorder.stop()
        self.services.output.shutdown()
        autosave = getattr(self, "autosave", None)
        if autosave is not None:
            autosave.stop(final_save=True)
        event.accept()
