"""Long-running load test ("soak test") for show readiness.

Runs the full application for hours with a demanding, constantly changing show and logs frame rate,
memory, GPU objects, handles and threads. Leaks show up as a steady slope after the warm-up.

    python tools/soak_test.py --hours 4 --out soak_output
    python tools/soak_test.py --minutes 20 --out soak_quick --tracemalloc     (leak hunting)

Show:
  * Folder Player (random clips, cross-fades, random start, max duration 4-8 s) on two layers
  * live camera (if one is connected) on its own layer
  * a long video layer, a second column with different clips; column launches with transitions
  * ALL effects: every 20 s the next group of effects goes onto the clips and the composition chain, so
    every filter runs again and again (feedback / history effects included)
  * LFO modulation, crossfader moves, folder skips, mapping on/off with two surfaces, flash guard on
  * churn every 2 min: a temporary layer with effects is created, played and removed (create/destroy paths)
  * output window (windowed), NDI output if the runtime is installed, a 10 s recording every 30 min

Writes <out>/soak.csv (one row per sample), <out>/report.txt (leak slopes, fps statistics, verdict) and
output screenshots every 30 min. Exit code 0 = PASS.
"""

from __future__ import annotations

import argparse
import collections
import csv
import gc
import os
import random
import shutil
import sys
import threading
import time
import traceback
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SAMPLE_S = 30.0
HITCH_S = 0.15
WARMUP_FRACTION = 0.25            # leak slopes are fitted after this part of the run
LEAK_LIMIT_MB_PER_H = 25.0        # committed memory growth above this = leak
MIN_FPS_FRACTION = 0.85           # average fps per sample must stay above this share of the target


def slope_per_hour(ts: list[float], values: list[float]) -> float:
    """Least-squares slope of values over time (per hour)."""
    n = len(ts)
    if n < 3:
        return 0.0
    mt, mv = sum(ts) / n, sum(values) / n
    den = sum((t - mt) ** 2 for t in ts)
    return 3600.0 * sum((t - mt) * (v - mv) for t, v in zip(ts, values)) / den if den else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=0.0)
    ap.add_argument("--minutes", type=float, default=0.0)
    ap.add_argument("--out", default=str(ROOT / "soak_output"))
    ap.add_argument("--tracemalloc", action="store_true", help="track Python allocations (slower)")
    ap.add_argument("--no-camera", action="store_true")
    ap.add_argument("--sample", type=float, default=SAMPLE_S)
    args = ap.parse_args()
    duration = args.hours * 3600 + args.minutes * 60 or 600.0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    if args.tracemalloc:
        tracemalloc.start(12)

    from lumina.core.logging_setup import setup_logging
    from lumina.app import configure_opengl, init_effects, Services
    setup_logging()
    configure_opengl()
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    from lumina.ui.theme import apply_theme
    apply_theme(app)
    init_effects()
    services = Services()
    assert services.start(), "engine init failed"
    from lumina.clips.clip import Clip
    from lumina.core import sysinfo
    from lumina.core.power import KEEP_AWAKE
    from lumina.effects.base import all_effects
    from lumina.inputs.camera import list_cameras
    from lumina.inputs.live import HUB
    from lumina.mapping.surface import Surface
    from lumina.modulation.model import Modulator
    from lumina.render.gl import LIVE
    from lumina.ui.main_window import MainWindow

    win = MainWindow(services)
    win.resize(1500, 900)
    win.show()
    KEEP_AWAKE.enable(app)
    s = services.session
    eng = services.engine
    log_file = open(out / "progress.log", "w", encoding="utf-8")

    def note(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        log_file.write(line + "\n")
        log_file.flush()

    # --- media --------------------------------------------------------------------------------------
    folder = out / "videos"
    if folder.exists():
        shutil.rmtree(folder)
    (folder / "sub").mkdir(parents=True)
    for i, p in enumerate(sorted((ROOT / "testmedia").glob("clip.*"))):
        shutil.copy(p, (folder / "sub" if i % 2 else folder) / p.name)
    recordings = sorted(ROOT.glob("*.mp4"))
    for p in recordings:
        shutil.copy(p, folder / p.name)
    (folder / "broken.mp4").write_bytes(os.urandom(20000))
    fp = s.media.add_live("folder", str(folder), "Soak folder")
    s.media.set_options(fp.uid, crossfade=1.0, random_start=True, max_enabled=True, max_min=4, max_max=8)
    files = s.media.import_files([str(p) for p in recordings] +
                                 [str(p) for p in sorted((ROOT / "testmedia").glob("*.*"))])
    videos = [i for i in files if i.is_video]
    images = [i for i in files if not i.is_video and i.ok]

    cam_item = None
    if not args.no_camera:
        cams = list_cameras()
        if cams:
            cam_item = s.media.add_live("camera", cams[0].device, cams[0].name)

    # --- layers / columns ------------------------------------------------------------------------------
    deck = s.layers
    while len(deck.columns) < 3:
        deck.add_column()
    l_folder = deck.add_layer(name="Folder A")
    l_folder.set_clip(0, Clip(fp.uid))
    l_folder.set_clip(1, Clip(videos[0].uid))
    l_folder2 = deck.add_layer(name="Folder B")
    l_folder2.set_clip(0, Clip(fp.uid))
    l_folder2.set_clip(1, Clip(fp.uid))
    l_folder2.set("blend_mode", "Screen")
    l_video = deck.add_layer(name="Video")
    l_video.set_clip(0, Clip(videos[-1].uid))
    l_video.set_clip(1, Clip(images[0].uid if images else videos[0].uid))
    l_video.set("blend_mode", "Add")
    l_video.set("opacity", 0.5)
    layers = [l_folder, l_folder2, l_video]
    if cam_item is not None:
        l_cam = deck.add_layer(name="Camera")
        l_cam.set_clip(0, Clip(cam_item.uid))
        l_cam.set_clip(1, Clip(cam_item.uid))
        l_cam.set("blend_mode", "Screen")
        l_cam.set("opacity", 0.6)
        layers.append(l_cam)
    deck.set_transition("Crossfade", 0.8)
    deck.launch_column(0)
    s.modulation.add(Modulator(target=f"layer:{l_video.uid}:opacity", source="lfo.sine", amount=0.3,
                               division="1/1"))
    s.modulation.add(Modulator(target="global:crossfader", source="lfo.triangle", mode="range",
                               division="4 Beats"))

    surf_a = Surface.rectangle("Left", 0.02, 0.05, 0.48, 0.95)
    surf_a.source = "composition"
    surf_b = Surface.rectangle("Right", 0.52, 0.05, 0.98, 0.95)
    surf_b.source = l_folder.uid
    s.mapping.add(surf_a)
    s.mapping.add(surf_b)
    s.output.update(active=True, fullscreen=False)

    ndi_cfg = None
    try:
        from lumina.ndi.lib import NDILib
        if NDILib.get() is not None:
            ndi_cfg = s.ndi.add()
            s.ndi.update(ndi_cfg.uid, name="Lumina Soak", width=640, height=360, fps=30.0, enabled=True)
    except Exception as exc:  # noqa: BLE001
        note(f"NDI not available: {exc}")

    effects = [d for d in all_effects()]
    random.Random(1).shuffle(effects)
    note(f"soak test: {duration / 3600:.2f} h, {len(effects)} effects, camera: "
         f"{cam_item.name if cam_item else 'none'}, NDI: {'on' if ndi_cfg else 'off'}, out: {out}")

    # --- scheduled actions --------------------------------------------------------------------------------
    rng = random.Random(7)
    state = {"fx_index": 0, "churn": None, "frames": 0, "max_gap": 0.0, "last_frame": time.perf_counter(),
             "effects_seen": set()}

    def on_frame():
        now = time.perf_counter()
        gap = now - state["last_frame"]
        state["max_gap"] = max(state["max_gap"], gap)
        state["last_frame"] = now
        stack = state.pop("stall_stack", None)
        if gap > HITCH_S and not first_frame_pending():
            name, at, took = state.get("last_action", ("-", 0.0, 0.0))
            hitches.append((round(gap * 1000), name, round((now - at) * 1000), round(took * 1000)))
            if stack:
                stall_stacks[stack] += 1
        state["frames"] += 1

    hitches: list[tuple[int, str, int, int]] = []     # (gap ms, last action, ms since it, ms it took)

    stall_stacks: collections.Counter = collections.Counter()
    main_ident = threading.get_ident()

    def stall_watch():
        """Sample the GUI thread's stack when a frame is late: names the code behind each hitch."""
        while not state.get("stop_watch"):
            time.sleep(0.02)
            late = time.perf_counter() - state["last_frame"]
            if late > 0.12 and "stall_stack" not in state:
                fr = sys._current_frames().get(main_ident)
                if fr is not None:
                    lines_ = [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_stack(fr)
                              if "soak_test" not in f.filename][-5:]
                    state["stall_stack"] = " <- ".join(reversed(lines_))

    threading.Thread(target=stall_watch, daemon=True, name="stall-watch").start()

    def first_frame_pending():
        return state.get("last_sample_t") is None

    eng.frame_rendered.connect(on_frame)

    def rotate_effects():
        """Next group of effects on the clips + composition chain (every effect runs in turn)."""
        groups = [l_folder.clip_at(0), l_folder2.clip_at(0), l_video.clip_at(0)]
        if cam_item is not None:
            groups.append(l_cam.clip_at(0))
        for clip in groups:
            if clip is None:
                continue
            for inst in list(clip.effects):
                clip.remove_effect(inst.uid)
            for _ in range(2):
                d = effects[state["fx_index"] % len(effects)]
                state["fx_index"] += 1
                clip.add_effect(d.id)
                state["effects_seen"].add(d.id)
        for inst in list(s.master_fx.effects):
            s.master_fx.remove_effect(inst.uid)
        d = effects[state["fx_index"] % len(effects)]
        state["fx_index"] += 1
        s.master_fx.add_effect(d.id)
        state["effects_seen"].add(d.id)

    def churn():
        """Create a layer with effects, play it for a while, remove it again (exercises cleanup)."""
        if state["churn"] is not None:
            deck.remove(state["churn"].uid)
            state["churn"] = None
            return
        tmp = deck.add_layer(name="Churn")
        tmp.set_clip(0, Clip(rng.choice(videos + [fp]).uid))
        tmp.clip_at(0).add_effect(rng.choice(effects).id)
        tmp.trigger(0, transition=False)
        tmp.set("opacity", 0.3)
        state["churn"] = tmp

    def record_clip():
        if services.recorder.state != "idle":
            return
        rec_dir = out / "recordings"
        rec_dir.mkdir(exist_ok=True)
        for old in rec_dir.glob("*"):
            old.unlink(missing_ok=True)       # keep the disk clean: only the latest test recording
        s.recording.set(folder=str(rec_dir))
        services.recorder.start()
        schedule_once(10.0, services.recorder.stop)

    once: list[tuple[float, object]] = []

    def schedule_once(delay, fn):
        once.append((time.monotonic() + delay, fn))

    def launch_column():
        col = rng.choice([0, 1, 2]) if rng.random() < 0.9 else 0
        state["launch_col"] = col
        deck.launch_column(col)

    def skip_folder():
        s.media.request_action(fp.uid, "skip")

    def toggle_mapping():
        s.mapping.set_enabled(not s.mapping.enabled)

    def toggle_crossfader():
        s.crossfader.set("enabled", not s.crossfader.enabled)

    def timed(fn):
        def run():
            t_start = time.perf_counter()
            try:
                fn()
            finally:
                name = fn.__name__ + (f"({state['launch_col']})" if fn is launch_column else "")
                state["last_action"] = (name, t_start, time.perf_counter() - t_start)
        run.__name__ = fn.__name__
        return run

    actions = [  # (interval s, function)
        (20.0, rotate_effects),
        (13.0, launch_column),
        (9.0, skip_folder),
        (45.0, toggle_mapping),
        (120.0, churn),
        (1800.0, record_clip),
        (300.0, toggle_crossfader),
    ]
    actions = [(iv, timed(fn)) for iv, fn in actions]
    next_run = [time.monotonic() + iv for iv, _ in actions]

    # --- sampling --------------------------------------------------------------------------------------
    rows = []
    fields = ["t_s", "fps", "fps_min_instant", "render_ms", "ram_mb", "private_mb", "handles", "threads",
              "gl_textures", "gl_framebuffers", "py_objects", "py_traced_mb", "folder_clips", "folder_bad",
              "camera_state", "camera_reconnects", "audio_status", "flash_limited_frames", "errors"]
    csv_file = open(out / "soak.csv", "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(csv_file, fieldnames=fields)
    writer.writeheader()
    errors: list[str] = []
    eng.error.connect(lambda m: errors.append(m))
    services.playback.source_error.connect(lambda uid, m: errors.append(m))

    def shot(name):
        arr = eng.read_texture("output")
        if arr is not None:
            from PySide6.QtGui import QImage
            QImage(arr.data, arr.shape[1], arr.shape[0], arr.shape[1] * 4,
                   QImage.Format.Format_RGBA8888).save(str(out / f"{name}.png"))

    def sample(t):
        gc.collect()
        frames, gap = state["frames"], state["max_gap"]
        dt = t - state.get("last_sample_t", 0.0) or 1.0
        state["frames"], state["max_gap"] = 0, 0.0
        state["last_sample_t"] = t
        fcap = HUB.capture(f"folder:{folder}")
        ccap = HUB.capture(f"camera:{cam_item.device}") if cam_item else None
        row = {
            "t_s": round(t, 1), "fps": round(frames / dt, 2),
            "fps_min_instant": round(1.0 / gap, 1) if gap > 0 else 0, "render_ms": round(eng.frame_ms, 2),
            "ram_mb": round(sysinfo.memory_mb(), 1), "private_mb": round(sysinfo.private_mb(), 1),
            "handles": sysinfo.handle_count(), "threads": sysinfo.thread_count(),
            "gl_textures": LIVE["textures"], "gl_framebuffers": LIVE["framebuffers"],
            "py_objects": len(gc.get_objects()),
            "py_traced_mb": round(tracemalloc.get_traced_memory()[0] / 1e6, 2) if args.tracemalloc else "",
            "folder_clips": fcap.clips_played if fcap else 0, "folder_bad": fcap.bad_count if fcap else 0,
            "camera_state": ccap.state if ccap else "", "camera_reconnects": ccap.reconnects if ccap else "",
            "audio_status": services.audio.status if services.audio else "",
            "flash_limited_frames": sum(g.limited_frames for g in eng.flash_guards.values()),
            "errors": len(errors),
        }
        rows.append(row)
        writer.writerow(row)
        csv_file.flush()
        return row

    snapshots = []
    type_counts = []
    t0 = time.monotonic()
    next_sample = t0 + args.sample
    next_shot = t0 + 60
    first_sample = True

    def type_histogram():
        hist = collections.Counter(type(o).__qualname__ for o in gc.get_objects())
        return hist

    def tick():
        # Driven by a QTimer inside app.exec(), like the real application (deleteLater only runs in a real
        # event loop, so a processEvents() loop would report every rebuilt widget as a leak).
        nonlocal next_sample, next_shot, first_sample
        now = time.monotonic()
        t = now - t0
        if t >= duration:
            driver.stop()
            app.exit(0)       # not quit(): in Qt 6 that closes the windows (unsaved-changes dialog)
            return
        for i, (iv, fn) in enumerate(actions):
            if now >= next_run[i]:
                next_run[i] = now + iv
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"action failed: {exc}")
                    note(f"action failed: {exc!r}")
        for item in [o for o in once if now >= o[0]]:
            once.remove(item)
            try:
                item[1]()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"action failed: {exc}")
        if now >= next_sample:
            if first_sample:
                state["frames"], state["max_gap"], first_sample = 0, 0.0, False
                state["last_sample_t"] = t
            else:
                row = sample(t)
                note(f"t={t / 60:6.1f} min fps {row['fps']:5.1f} (min {row['fps_min_instant']:5.1f}) "
                     f"render {row['render_ms']:5.2f} ms  RAM {row['ram_mb']:7.1f}  private {row['private_mb']:7.1f}"
                     f"  handles {row['handles']}  threads {row['threads']}  tex {row['gl_textures']} "
                     f"fbo {row['gl_framebuffers']}  objs {row['py_objects']}"
                     + (f"  traced {row['py_traced_mb']} MB" if args.tracemalloc else "")
                     + f"  clips {row['folder_clips']}  cam {row['camera_state']}  err {row['errors']}")
                n_total = max(5, int(duration / args.sample) - 2)
                if len(rows) in (4, n_total):
                    type_counts.append(type_histogram())
                    if args.tracemalloc:
                        snapshots.append(tracemalloc.take_snapshot())
            next_sample = now + args.sample
        if now >= next_shot:
            shot(f"output_{int(t / 60):04d}min")
            next_shot = now + 1800

    driver = QTimer()
    driver.setTimerType(Qt.TimerType.PreciseTimer)
    driver.timeout.connect(tick)
    driver.start(10)
    app.exec()
    state["stop_watch"] = True

    # --- report ----------------------------------------------------------------------------------------
    lines = [f"Lumina soak test · {time.strftime('%Y-%m-%d %H:%M')} · {duration / 3600:.2f} h",
             f"camera: {cam_item.name if cam_item else 'none'} · NDI: {'on' if ndi_cfg else 'off'} · "
             f"effects exercised: {len(state['effects_seen'])}/{len(effects)}", ""]
    ok = True
    warm = [r for r in rows if r["t_s"] >= duration * WARMUP_FRACTION]
    if len(warm) >= 3:
        ts = [r["t_s"] for r in warm]
        for key, limit, unit in (("private_mb", LEAK_LIMIT_MB_PER_H, "MB/h"), ("ram_mb", LEAK_LIMIT_MB_PER_H, "MB/h"),
                                 ("handles", 200, "/h"), ("threads", 2, "/h"), ("gl_textures", 5, "/h"),
                                 ("gl_framebuffers", 5, "/h"), ("py_objects", 20000, "/h")):
            vals = [float(r[key]) for r in warm]
            sl = slope_per_hour(ts, vals)
            bad = sl > limit
            ok &= not bad
            lines.append(f"{'LEAK' if bad else 'ok  '} {key:16s} {vals[0]:10.1f} -> {vals[-1]:10.1f}  "
                         f"slope {sl:+9.1f} {unit} (limit {limit})")
    fps = [r["fps"] for r in rows]
    target = eng.fps_limit
    if fps:
        low = [f for f in fps if f < MIN_FPS_FRACTION * target]
        ok &= len(low) <= max(1, len(fps) // 50)
        lines.append(f"{'ok  ' if len(low) <= max(1, len(fps) // 50) else 'SLOW'} fps avg {sum(fps) / len(fps):.1f}, "
                     f"min sample {min(fps):.1f}, target {target:.0f}, samples below "
                     f"{MIN_FPS_FRACTION:.0%}: {len(low)}/{len(fps)}")
        lines.append(f"     worst single frame gap: {1000 / max(min(r['fps_min_instant'] or 1e9 for r in rows), 1e-6):.0f} ms")
    if hitches:
        by_cause = collections.defaultdict(list)
        for gap, name, since, took in hitches:
            by_cause[name if since < 1500 else "(no action within 1.5 s)"].append(gap)
        lines.append(f"     frame gaps > {HITCH_S * 1000:.0f} ms: {len(hitches)} "
                     f"({len(hitches) / max(duration / 3600, 1e-6):.0f}/h); by preceding action:")
        for name, gaps in sorted(by_cause.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"        {name:28s} {len(gaps):5d} x  max {max(gaps)} ms  median {sorted(gaps)[len(gaps) // 2]} ms")
    if stall_stacks:
        lines.append("     GUI thread stacks 120 ms into a hitch (most frequent first):")
        for st, n in stall_stacks.most_common(8):
            lines.append(f"        {n:4d} x  {st}")
    lines.append(f"     folder clips played: {rows[-1]['folder_clips'] if rows else 0}, broken skipped: "
                 f"{rows[-1]['folder_bad'] if rows else 0}")
    lines.append(f"     flash guard limited frames: {rows[-1]['flash_limited_frames'] if rows else 0}")
    lines.append(f"     errors: {len(errors)}" + (f" (first: {errors[0]})" if errors else ""))
    ok &= not any("Render error" in e for e in errors)
    if len(type_counts) == 2:
        grown = [(n, c) for n, c in (type_counts[1] - type_counts[0]).most_common(10)]
        if grown:
            lines.append("\nPython object types that grew (after warm-up):")
            lines.extend(f"  {c:+8d}  {n}" for n, c in grown)
    if len(snapshots) == 2:
        lines.append("\nTop Python allocation growth:")
        for stat in snapshots[1].compare_to(snapshots[0], "traceback")[:12]:
            lines.append(f"  {stat.size_diff / 1e3:+9.1f} kB  {stat.count_diff:+7d}  {stat.traceback.format()[-1].strip()}")
            for fr in stat.traceback.format()[-6:-1]:
                lines.append(f"        {fr.strip()}")
    from lumina.render import gl as glmod
    if glmod.TRACK:
        lines.append("\nLive textures by creation site (LUMINA_GL_TRACK=1):")
        for count, origin in glmod.live_texture_origins(8):
            lines.append(f"  {count:5d} x")
            lines.extend("        " + ln for ln in origin.strip().splitlines()[-8:])
    lines.append("")
    lines.append("RESULT: " + ("PASS" if ok else "FAIL"))
    (out / "report.txt").write_text("\n".join(lines), encoding="utf-8")
    note("\n".join(lines))
    shot("output_final")

    s.output.update(active=False)
    if services.recorder.state != "idle":
        services.recorder.stop()
    s.set_modified(False)
    KEEP_AWAKE.disable()
    win.close()
    services.shutdown()
    csv_file.close()
    log_file.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
