"""Profile the main thread with a heavy show (many layers, effects, surfaces).

    python tools/profile_render.py [seconds]
"""

import cProfile
import pstats
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 8
    from lumina.app import configure_opengl, init_effects, Services
    configure_opengl()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    from lumina.ui.theme import apply_theme
    apply_theme(app)
    init_effects()
    services = Services()
    services.start()
    from lumina.ui.main_window import MainWindow
    from lumina.mapping.surface import Surface
    win = MainWindow(services)
    win.show()
    s = services.session
    media = sorted(ROOT.glob("*.mp4")) + sorted((ROOT / "testmedia").glob("clip.*"))
    items = s.media.import_files(media)
    for i, item in enumerate(items):
        layer = s.layers.add_layer(item.uid)
        layer.set("opacity", 0.6)
        layer.set("blend_mode", ["Normal", "Screen", "Add", "Overlay", "Difference"][i % 5])
        for eid in ("hue", "blur", "rgb_split"):
            layer.add_effect(eid)
    for k in range(4):
        surf = Surface.rectangle(f"S{k}", 0.05 + k * 0.23, 0.1, 0.25 + k * 0.23, 0.9)
        surf.source = s.layers.layers[k % len(s.layers)].uid
        s.mapping.add(surf)
    win.tabs.setCurrentIndex(1)

    prof = cProfile.Profile()
    t0 = time.perf_counter()
    samples = []

    def tick():
        if time.perf_counter() - t0 > 2 and not prof_started[0]:
            prof.enable()
            prof_started[0] = True
        samples.append(services.engine.fps)
        if time.perf_counter() - t0 > seconds:
            prof.disable()
            timer.stop()
            s.set_modified(False)
            win.close()
            app.quit()

    prof_started = [False]
    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(100)
    app.exec()
    services.shutdown()
    print(f"layers={len(s.layers)} fps(last)={samples[-1]:.1f} render_ms={services.engine.frame_ms:.2f}")
    st = pstats.Stats(prof)
    st.sort_stats("cumulative").print_stats(35)


if __name__ == "__main__":
    main()
