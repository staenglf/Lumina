"""End-to-end GUI smoke test.

Starts the full application, builds a show (media, layers, blend modes,
effects, mapping surfaces with their own media, output window), runs it for a
while and writes screenshots + a report.

    python tools/smoke_test.py [seconds] [output_dir]
"""

from __future__ import annotations

import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def rss_mb() -> float:
    """Resident memory of this process (Windows), in MB."""
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                           "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                           "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    get_proc = ctypes.windll.kernel32.GetCurrentProcess
    get_proc.restype = wintypes.HANDLE  # default c_int would truncate the pseudo handle
    info = ctypes.windll.psapi.GetProcessMemoryInfo
    info.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    info(get_proc(), ctypes.byref(pmc), pmc.cb)
    return pmc.WorkingSetSize / 1e6


def main():
    duration = float(sys.argv[1]) if len(sys.argv) > 1 else 12.0
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "smoke_output"
    out_dir.mkdir(parents=True, exist_ok=True)

    from lumina.core.logging_setup import setup_logging
    from lumina.app import configure_opengl, init_effects, Services
    setup_logging()
    configure_opengl()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    from lumina.ui.theme import apply_theme
    apply_theme(app)
    init_effects()
    services = Services()
    assert services.start(), "engine init failed"
    from lumina.ui.main_window import MainWindow
    from lumina.mapping.surface import Surface
    from lumina.project.io import save_project, load_project

    win = MainWindow(services)
    win.resize(1600, 960)
    win.show()
    s = services.session
    report = []
    errors = []
    services.engine.error.connect(errors.append)

    media = sorted(ROOT.glob("*.mp4")) + sorted((ROOT / "testmedia").glob("*.*"))
    items = win.library.import_files([str(p) for p in media])
    report.append(f"imported {len(items)} media: {[i.name for i in items]}")
    by_name = {i.name: i for i in items}
    vids = [i for i in items if i.is_video]

    # three video layers with different opacity / blend modes and effect chains
    l1 = s.layers.add_layer(vids[0].uid, name="Base")
    l2 = s.layers.add_layer(vids[1].uid, name="Screen")
    l2.set("blend_mode", "Screen"); l2.set("opacity", 0.7)
    l2.add_effect("hue"); fx = l2.add_effect("rgb_split"); l2.set_effect_value(fx.uid, "amount", 14)
    l3 = s.layers.add_layer(by_name["clip"].uid if "clip" in by_name else vids[0].uid, name="Overlay")
    l3.set("blend_mode", "Overlay"); l3.set("opacity", 0.5)
    for eid in ("blur", "posterize", "vignette"):
        l3.add_effect(eid)
    l4 = s.layers.add_layer(by_name["alpha_gradient"].uid, name="Alpha PNG")
    l4.set("blend_mode", "Add"); l4.set("opacity", 0.4)
    s.layers.set_current(l2.uid)

    def shot(name):
        app.processEvents()
        win.grab().save(str(out_dir / f"{name}.png"))
        arr = services.engine.read_texture("output")
        if arr is not None:
            from PySide6.QtGui import QImage
            QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4,
                   QImage.Format.Format_RGBA8888).save(str(out_dir / f"{name}_output.png"))

    steps = []

    def at(t, fn):
        steps.append((t, fn))

    def build_mapping():
        win.tabs.setCurrentIndex(1)
        m = s.mapping
        wall = Surface.rectangle("Wall", 0.05, 0.05, 0.62, 0.7)
        wall.move_vertex(1, (0.66, 0.12))         # perspective corner pin
        table = Surface.polygon("Table", [[0.15, 0.78], [0.6, 0.74], [0.7, 0.95], [0.08, 0.96]])
        circle = Surface.ellipse("Disc", 0.82, 0.35, 0.12, 0.12 * 16 / 9)
        star = Surface.polygon("Star", [[0.82, 0.62], [0.85, 0.74], [0.97, 0.75], [0.87, 0.82], [0.9, 0.95],
                                        [0.82, 0.87], [0.74, 0.95], [0.77, 0.82], [0.67, 0.75], [0.79, 0.74]])
        for surf in (wall, table, circle, star):
            m.add(surf)
        win.mapping.assign_media(table.uid, vids[1].uid)
        win.mapping.assign_media(circle.uid, by_name["animated"].uid if "animated" in by_name else vids[0].uid)
        win.mapping.assign_media(star.uid, by_name["pattern"].uid)
        m.set_current(wall.uid)
        report.append(f"surfaces: {[(x.name, x.source[:6]) for x in m.surfaces]}")

    def open_output():
        s.output.update(fullscreen=False, active=True)

    def live_edit():
        # simulate editing while output is live: move a vertex, rotate the disc
        m = s.mapping
        wall = m.surfaces[0]
        wall.move_vertex(3, (0.02, 0.75)); m.notify(wall.uid)
        disc = m.surfaces[2]
        disc.rotate(0.4, m.canvas_size); m.notify(disc.uid)

    def roundtrip():
        path = out_dir / "smoke.lumina"
        save_project(s, path)
        n_layers, n_surf = len(s.layers), len(s.mapping)
        load_project(s, path, restore_output=False)
        report.append(f"project roundtrip: layers {n_layers}->{len(s.layers)}, surfaces {n_surf}->{len(s.mapping)}")
        assert len(s.layers) == n_layers and len(s.mapping) == n_surf

    at(1.5, lambda: shot("01_composition"))
    at(2.0, build_mapping)
    at(3.0, lambda: shot("02_mapping_editor"))
    at(3.2, open_output)
    at(4.5, lambda: shot("03_output_open"))
    at(5.0, live_edit)
    at(5.5, lambda: shot("04_live_edit"))
    at(6.0, lambda: s.mapping.set_test_pattern(True))
    at(6.6, lambda: shot("05_test_pattern"))
    at(7.0, lambda: s.mapping.set_test_pattern(False))
    at(7.2, roundtrip)
    at(8.5, lambda: shot("06_after_reload"))
    at(9.0, lambda: (win.docks["output"].raise_(), win.tabs.setCurrentIndex(0)))
    at(9.6, lambda: shot("07_output_panel"))
    at(9.8, lambda: win.docks["inspector"].raise_())

    tracemalloc.start()
    t0 = time.perf_counter()
    fps_samples = []
    rss_log: dict[int, tuple[float, float]] = {}
    mem0 = None

    def tick():
        nonlocal mem0
        t = time.perf_counter() - t0
        while steps and steps[0][0] <= t:
            _, fn = steps.pop(0)
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                import traceback
                errors.append(f"step failed: {exc}\n{traceback.format_exc()}")
        if t > 2:
            fps_samples.append(services.engine.fps)
        for mark, label in ((1.4, "composition tab"), (2.9, "mapping editor"), (4.4, "output window open"),
                            (duration - 0.2, "steady state (output open)")):
            if mark <= t < mark + 0.05:
                report.append(f"fps @ {label}: {services.engine.fps:.1f} (render {services.engine.frame_ms:.1f} ms)")
        if mem0 is None and t > 9:
            mem0 = tracemalloc.get_traced_memory()[0]
        if duration > 30 and t > 10 and int(t) % 30 == 0 and int(t) not in rss_log:
            rss_log[int(t)] = (rss_mb(), services.engine.fps)
        if t >= duration:
            timer.stop()
            mem1 = tracemalloc.get_traced_memory()[0]
            report.append(f"engine fps avg {sum(fps_samples) / max(len(fps_samples), 1):.1f}, "
                          f"min {min(fps_samples or [0]):.1f}, render {services.engine.frame_ms:.2f} ms")
            if mem0:
                report.append(f"python heap growth after warm-up: {(mem1 - mem0) / 1e6:.2f} MB")
            for sec, (mb, fps) in sorted(rss_log.items()):
                report.append(f"  t={sec:4d}s  RSS {mb:7.1f} MB  fps {fps:5.1f}")
            for uid in [l.uid for l in s.layers]:
                src = services.playback.source_for(uid)
                if src is not None and getattr(src, "error", None):
                    errors.append(f"decoder error: {src.error}")
            s.set_modified(False)
            win.close()
            app.quit()

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(50)
    app.exec()
    services.shutdown()
    report.append(f"errors: {errors or 'none'}")
    text = "\n".join(report)
    (out_dir / "report.txt").write_text(text, encoding="utf-8")
    print(text)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
