"""Show safety: last-state autosave / restore, keep-awake, status bar statistics."""

import json

from conftest import pump

from lumina.clips.clip import Clip


def test_autosave_and_restore(services, tmp_path, testmedia):
    from lumina.project.autosave import AutosaveManager, read_meta, restore_state, write_state
    from lumina.project.io import save_project
    s = services.session
    s.clear()
    [vid] = s.media.import_files([testmedia / "clip.mkv"])
    layer = s.layers.add_layer(name="Show")
    layer.set_clip(0, Clip(vid.uid))
    layer.set_clip(1, Clip(vid.uid))
    layer.trigger(1, transition=False)
    s.crossfader.set("position", 0.3)
    project = tmp_path / "show.lumina"
    save_project(s, project)
    layer.set("opacity", 0.5)                      # unsaved change
    state = tmp_path / "last_state.lumina"
    mgr = AutosaveManager(s, state)
    mgr.save_now()
    meta = read_meta(state)
    assert meta["project_path"] == str(project) and meta["modified"] is True and not meta["clean_exit"]
    # "restart": empty session, then restore
    s.clear()
    assert not len(s.layers)
    warnings, meta = restore_state(s, state)
    assert not warnings
    restored = s.layers.layers[0]
    assert restored.name == "Show" and restored.active_column == 1 and abs(restored.opacity - 0.5) < 1e-6
    assert abs(s.crossfader.position - 0.3) < 1e-6
    assert s.path == str(project) and s.modified                 # Save still goes to the project
    # debounced write after a change
    import lumina.project.autosave as autosave
    n = mgr.writes
    mgr._debounce.setInterval(100)
    restored.set("opacity", 0.8)
    pump(services, 0.4)
    assert mgr.writes > n
    assert abs(json.loads(state.read_text())["layers"][0]["opacity"] - 0.8) < 1e-6
    mgr.stop(final_save=True)
    assert read_meta(state)["clean_exit"] is True
    # untitled show: restored without a path, marked modified
    s.clear()
    write_state(s, state)
    restore_state(s, state)
    assert s.path is None and s.modified
    assert autosave.PERIODIC_S > 0


def test_autosave_survives_write_errors(services, tmp_path):
    from lumina.project.autosave import AutosaveManager
    mgr = AutosaveManager(services.session, tmp_path / "missing_dir" / "state.lumina")
    assert mgr.save_now() is False and mgr.last_error                  # logged, no exception
    mgr.stop(final_save=False)


def test_keep_awake_sets_display_required():
    import ctypes
    from lumina.core.power import KeepAwake

    def state():
        v = ctypes.c_ulong()
        ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(v), ctypes.sizeof(v))
        return v.value

    k = KeepAwake("Lumina test")
    assert k.enable()
    try:
        assert state() & 0x2                                          # ES_DISPLAY_REQUIRED
    finally:
        k.disable()
    assert not k.active


def test_status_bar_shows_fps_and_memory(services):
    from lumina.ui.main_window import MainWindow
    win = MainWindow(services)
    try:
        win._update_stats()
        text = win.stats.text()
        assert "fps" in text and "RAM" in text and "MB" in text
        tip = win.stats.toolTip()
        assert "textures" in tip and "handles" in tip and "Flash guard: on" in tip
    finally:
        win.session.set_modified(False)
        win.close()
        win.deleteLater()
        pump(services, 0.1)


def test_live_input_lingers_over_column_switches(services, tmp_path):
    """A camera/folder player that no clip uses keeps running for a while (no restart, no GUI stall)."""
    from lumina.inputs.live import HUB
    s = services.session
    item = s.media.add_live("folder", str(tmp_path), "Folder")
    key = f"folder:{tmp_path}"
    old_linger = HUB._linger["folder"]
    HUB._linger["folder"] = 0.5
    try:
        layer = s.layers.add_layer()
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
        pump(services, 0.2)
        cap = HUB.capture(key)
        assert cap is not None and HUB.running()[key] == 1
        layer.clear(transition=False)
        pump(services, 0.2)
        assert key not in HUB.running() and key in HUB.idle() and HUB.capture(key) is cap  # unused, running
        layer.trigger(0, transition=False)                                        # back within the linger time
        pump(services, 0.2)
        assert HUB.capture(key) is cap and HUB.running()[key] == 1 and not HUB.idle()  # same instance
        layer.clear(transition=False)
        pump(services, 2.0)
        assert HUB.capture(key) is None and not HUB.idle()                        # stopped after linger time
        assert cap._thread is None or not cap._thread.is_alive()
        # removing the library item stops a lingering input right away
        layer.trigger(0, transition=False)
        pump(services, 0.2)
        layer.clear(transition=False)
        pump(services, 0.1)
        assert key in HUB.idle()
        s.layers.remove(layer.uid)
        s.media.remove(item.uid)
        pump(services, 0.2)
        assert HUB.capture(key) is None and not HUB.idle()
    finally:
        HUB._linger["folder"] = old_linger
        HUB.stop(key)


def test_effect_shaders_are_precompiled_in_spare_time(services):
    import time
    from lumina.effects.base import all_effects
    eng = services.engine
    ids = {d.id for d in all_effects()}
    eng.start()
    eng._started_at -= 60                      # skip the start-up delay
    try:
        end = time.time() + 15
        while time.time() < end and not ids <= set(eng._effect_programs):
            services.app.processEvents()
            time.sleep(0.005)
    finally:
        eng.stop()
    assert ids <= set(eng._effect_programs)
