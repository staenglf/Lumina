"""Built-in self test: `Lumina.exe --selftest [media_folder]`.

Verifies on the target machine that decoding (bundled FFmpeg), the OpenGL
pipeline, effects, plugins, mapping, the clip grid (columns, transitions,
crossfader, transforms), recording, OSC/MIDI libraries and live input
discovery (cameras, NDI runtime) work. Missing optional hardware or runtimes
(camera, NDI, MIDI device, hardware encoder) are reported as INFO, not failures.
Writes a report to %APPDATA%\\Lumina\\selftest.txt and exits with 0 (ok) or 1 (failure).
"""

from __future__ import annotations

import time
import traceback
from pathlib import Path

from lumina.core.paths import user_data_dir


def run_selftest(app, services, media_dir: str | None) -> int:
    from lumina.effects.base import all_effects
    from lumina.mapping.surface import Surface
    from lumina.media.probe import is_supported

    lines, ok = [], True

    def check(cond, msg):
        nonlocal ok
        lines.append(("OK   " if cond else "FAIL ") + msg)
        ok = ok and bool(cond)

    def info(msg):
        lines.append("INFO " + msg)

    try:
        import av
        check(True, f"PyAV {av.__version__}, FFmpeg libavcodec {av.library_versions['libavcodec']}")
        effects = all_effects()
        failed = [d.id for d in effects if not services.engine.compile_effect(d)]
        check(not failed, f"{len(effects)} effects compiled (failed: {failed or 'none'})")
        check(any(d.id.startswith("plugin.") for d in effects), "example plugin loaded")

        folder = Path(media_dir) if media_dir else None
        files = sorted(p for p in folder.iterdir() if is_supported(p)) if folder and folder.is_dir() else []
        session = services.session
        items = session.media.import_files(files)
        good = [i for i in items if i.ok]
        check(len(good) == len(items), f"imported {len(good)}/{len(items)} media from {folder}")
        from lumina.clips.clip import Clip
        for i, item in enumerate(good[:6]):
            layer = session.layers.add_layer(item.uid)
            layer.set("opacity", 0.7)
            layer.set("blend_mode", ["Normal", "Screen", "Add"][i % 3])
            layer.add_effect("hue")
            layer.active_clip.set("transform.scale", 0.8)
            layer.active_clip.set("transform.rotation", 5.0 * i)
            layer.set_clip(1, Clip(good[(i + 1) % len(good)].uid))
            layer.clip_at(1).add_effect(["kaleidoscope", "trails", "shift_glitch"][i % 3])
        session.layers.set_transition("Crossfade", 0.5)
        if session.layers.layers:
            s = Surface.rectangle("Selftest", 0.1, 0.1, 0.9, 0.9)
            s.move_vertex(1, (0.95, 0.2))
            s.source = session.layers.layers[0].uid
            session.mapping.add(s)
        end = time.time() + 3.0
        while time.time() < end:
            app.processEvents()
            time.sleep(0.005)
        out = services.engine.read_texture("output")
        check(out is not None, "output texture readable")
        if session.layers.layers:
            session.layers.launch_column(1)
            end = time.time() + 1.0
            while time.time() < end:
                app.processEvents()
                time.sleep(0.005)
            check(all(l.active_column == 1 and l.transition_from is None for l in session.layers),
                  "column launch with crossfade transition completed")
            _check_recording(app, services, check, info)
        if files:
            check(out is not None and out[..., :3].mean() > 1, "output contains rendered content")
            for layer in session.layers:
                src = services.playback.source_for(layer.uid)
                check(src is not None and getattr(src, "error", None) is None,
                      f"layer '{layer.name}' playing without decoder errors")
        if folder and any(i.is_video for i in good):
            _check_folder_player(app, services, str(folder), check)
        _check_matting(check, info)
        guard = services.engine.flash_guards["composition"]
        check(session.flash_guard and guard._frame > 10,
              f"flash guard running ({guard._frame} frames checked, max {session.strobe_limit_hz:g} flashes/s)")
        check(services.engine.fps > 5, f"engine running at {services.engine.fps:.1f} fps")
        _check_io(check, info)
    except Exception:  # noqa: BLE001
        check(False, "exception:\n" + traceback.format_exc())

    lines.append("RESULT: " + ("PASS" if ok else "FAIL"))
    report = "\n".join(lines)
    (user_data_dir() / "selftest.txt").write_text(report, encoding="utf-8")
    return 0 if ok else 1


def _check_folder_player(app, services, folder: str, check) -> None:
    """Folder player on the media folder: random clips with cross-fades, shared by two layers."""
    from lumina.clips.clip import Clip
    from lumina.inputs.live import HUB
    session = services.session
    item = session.media.add_live("folder", folder, "Selftest folder")
    session.media.set_options(item.uid, crossfade=0.3, max_enabled=True, max_min=1.0, max_max=1.0)
    layers = [session.layers.add_layer(name=f"Folder {n}") for n in (1, 2)]
    for layer in layers:
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
    end = time.time() + 4.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    key = f"folder:{folder}"
    cap = HUB.capture(key)
    check(cap is not None and HUB.running().get(key) == 2 and cap.latest() is not None
          and cap.clips_played >= 2,
          f"folder player: {cap.clips_played if cap else 0} clips played, decoded once for 2 layers"
          + (f" ({cap.status_text()})" if cap else ""))
    for layer in layers:
        session.layers.remove(layer.uid)
    app.processEvents()


def _check_matting(check, info) -> None:
    """Person Cutout: runtime bundled? With the (separate) model file: one real run on the GPU."""
    try:
        import onnxruntime as ort
        check("DmlExecutionProvider" in ort.get_available_providers(), f"onnxruntime {ort.__version__} with DirectML")
    except ImportError as exc:
        check(False, f"onnxruntime missing: {exc}")
        return
    import numpy as np

    from lumina.ai.matting import INPUT_SIZES, RvmBackend, find_model, frame_to_rgb, model_folder
    from lumina.playback.frames import FrameData
    if find_model() is None:
        info(f"person matting model not installed ({model_folder()})")
        return
    w, h = INPUT_SIZES[0]
    backend, state = RvmBackend(), None
    rgb = frame_to_rgb(FrameData.from_rgba(np.full((h, w, 4), 90, np.uint8)), (w, h))
    for _ in range(3):
        t0 = time.perf_counter()
        mask, state = backend.run(rgb, state)
        ms = 1000 * (time.perf_counter() - t0)
    check(mask.shape == (h, w) and mask.mean() < 60, f"person matting on {backend.device}, {ms:.0f} ms per picture")


def _check_recording(app, services, check, info) -> None:
    import tempfile

    import av

    from lumina.capture.recorder import pick_h264_encoder
    info(f"H.264 encoder: {pick_h264_encoder()}")
    folder = tempfile.mkdtemp(prefix="lumina_selftest_")
    services.session.recording.set(folder=folder, sources=["composition"], format="MP4 (H.264)", fps=30.0,
                                   width=640, height=360)
    services.recorder.start()
    services.recorder.wait_started()
    end = time.time() + 1.5
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    paths = services.recorder.stop()
    frames = 0
    if paths:
        with av.open(paths[0]) as c:
            frames = sum(1 for _ in c.decode(video=0))
    check(frames >= 30 and not services.recorder.last_error,
          f"recorded {frames} frames to MP4 {services.recorder.last_error or ''}".strip())


def _check_io(check, info) -> None:
    try:
        import pythonosc  # noqa: F401
        from pythonosc.osc_server import BlockingOSCUDPServer  # noqa: F401
        check(True, "python-osc available")
    except ImportError as exc:
        check(False, f"python-osc missing: {exc}")
    try:
        import rtmidi  # noqa: F401
        from lumina.control.midi import available_ports
        ports = available_ports()
        check(True, f"python-rtmidi available ({len(ports)} MIDI input(s): {', '.join(ports) or 'none'})")
    except Exception as exc:  # noqa: BLE001
        check(False, f"MIDI unavailable: {exc}")
    from lumina.inputs.camera import list_cameras
    cams = list_cameras()
    info(f"{len(cams)} camera(s): {', '.join(c.name for c in cams) or 'none'}")
    from lumina.ndi.lib import NDILib
    info(f"NDI: {NDILib.status()}")
