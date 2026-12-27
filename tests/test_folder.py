"""Folder player: scanning, random endless playback, pre-loading, cross-fade, skip / pause, broken files,
one decode for several grid cells, GPU cross-fade."""

import os
import shutil
import time

import numpy as np
import pytest
from conftest import ROOT, pump

from lumina.clips.clip import Clip
from lumina.inputs import folder as fmod
from lumina.inputs.folder import FolderCapture, normalize_options, scan_folder


@pytest.fixture
def media_folder(tmp_path, testmedia):
    root = tmp_path / "videos"
    (root / "sub" / "deeper").mkdir(parents=True)
    shutil.copy(testmedia / "clip.avi", root / "a.avi")
    shutil.copy(testmedia / "clip.mkv", root / "sub" / "b.mkv")
    shutil.copy(testmedia / "clip.mov", root / "sub" / "deeper" / "c.mov")
    (root / "broken.mp4").write_bytes(os.urandom(50_000))          # not a video
    (root / "notes.txt").write_text("ignore me")
    (root / ".hidden.mp4").write_bytes(b"x" * 100)
    return root


def _run(cap, seconds, on_frame=None):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        f = cap.latest()
        if on_frame:
            on_frame(f)
        time.sleep(0.01)


def _wait(cap, cond, timeout):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        cap.latest()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def _start(root, **options):
    cap = FolderCapture(f"folder:{root}", str(root))
    cap.configure(options)
    cap.start()
    return cap


def test_scan_includes_subfolders(media_folder):
    found = scan_folder(str(media_folder))
    names = sorted(os.path.basename(p) for p in found)
    assert names == ["a.avi", "b.mkv", "broken.mp4", "c.mov"]       # txt and hidden files ignored


def test_options_are_clamped():
    o = normalize_options({"crossfade": 9, "max_min": 50, "max_max": 10, "bogus": 1})
    assert o["crossfade"] == 3.0 and o["max_max"] == 50 and "bogus" not in o


def test_random_endless_playback_skips_broken(media_folder):
    cap = _start(media_folder, crossfade=0.4, max_enabled=True, max_min=1.0, max_max=1.2)
    try:
        played, gaps, mixes = [], [], []
        first_seen = [False]

        def on_frame(f):
            if f is None:
                if first_seen[0]:
                    gaps.append(1)
                return
            first_seen[0] = True
            if f.mix_from is not None:
                mixes.append(f.mix)
            if not played or played[-1] != cap.current_path:
                played.append(cap.current_path)

        _run(cap, 9.0, on_frame)
        assert len(played) >= 5, played
        assert all(a != b for a, b in zip(played, played[1:]))       # never the same clip twice in a row
        assert all(not p.endswith("broken.mp4") for p in played)
        assert {os.path.basename(p) for p in played} == {"a.avi", "b.mkv", "c.mov"}
        assert not gaps                                               # never an empty frame once started
        assert mixes and min(mixes) < 0.5 < max(mixes)                # cross-fades happened
        assert any(p.endswith("broken.mp4") for p, _ in cap.bad_log)
        assert cap.bad_count == 1 and cap.error is None
        assert "1 skipped" in cap.status_text()
    finally:
        cap.stop()


def test_new_files_are_detected(tmp_path, testmedia, monkeypatch):
    monkeypatch.setattr(fmod, "RESCAN_S", 0.2)
    root = tmp_path / "grow"
    root.mkdir()
    shutil.copy(testmedia / "clip.mkv", root / "one.mkv")
    cap = _start(root, crossfade=0.0, max_enabled=True, max_min=1.0, max_max=1.0)
    try:
        assert _wait(cap, lambda: cap.file_count == 1 and cap.current_path, 5)
        (root / "new").mkdir()
        shutil.copy(testmedia / "clip.mov", root / "new" / "two.mov")
        assert _wait(cap, lambda: cap.file_count == 2, 5)              # taken once it stopped changing
        assert _wait(cap, lambda: cap.current_path.endswith("two.mov"), 8)
    finally:
        cap.stop()


def test_skip_and_pause(media_folder):
    cap = _start(media_folder, crossfade=0.3)           # no max duration: clips play to their end (3.9 s)
    try:
        assert _wait(cap, lambda: cap.current_path and cap._next is not None, 8)
        first = cap.current_path
        cap.skip()
        assert _wait(cap, lambda: cap.current_path != first, 2)
        # pause: the position does not advance and no clip switch happens
        assert _wait(cap, lambda: cap._next is not None, 8)
        cap.configure({**cap.options, "paused": True})
        pos = cap._cur.src.timeline_position()
        path = cap.current_path
        _run(cap, 0.6)
        assert abs(cap._cur.src.timeline_position() - pos) < 0.05 and cap.current_path == path
        assert "paused" in cap.status_text()
        cap.skip()                                       # skip while paused: hard cut, stays paused
        assert _wait(cap, lambda: cap.current_path != path, 2)
        assert cap._old is None
        cap.configure({**cap.options, "paused": False})
        pos = cap._cur.src.timeline_position()
        _run(cap, 0.5)
        assert cap._cur.src.timeline_position() > pos + 0.2
    finally:
        cap.stop()


def test_random_start_and_max_duration_plan():
    cap = FolderCapture("folder:x", "x")
    cap.configure({"random_start": True, "max_enabled": True, "max_min": 20, "max_max": 60})
    for _ in range(50):
        entry, length = cap._plan(300.0)
        assert 0 <= entry <= 300 - 20 and 20 <= length <= 60 and entry + length <= 300.0 + 1e-6
    entry, length = cap._plan(10.0)                      # short clip: from the start, whole clip
    assert entry == 0 and length == 10.0
    cap.configure({"random_start": True})
    entries = [cap._plan(100.0)[0] for _ in range(30)]
    assert max(entries) > 1 and all(e + l == pytest.approx(100.0) for e, l in [cap._plan(100.0)])
    cap.configure({})
    assert cap._plan(100.0) == (0.0, 100.0)
    assert cap._plan(0.0)[1] == fmod.FALLBACK_LENGTH_S   # unknown duration


def test_random_entry_point_is_used(tmp_path):
    vids = sorted(ROOT.glob("*.mp4"), key=lambda p: -p.stat().st_size)
    if not vids:
        pytest.skip("no long test video")
    root = tmp_path / "long"
    root.mkdir()
    shutil.copy(vids[0], root / "long.mp4")
    cap = _start(root, random_start=True, max_enabled=True, max_min=2, max_max=3)
    try:
        assert _wait(cap, lambda: cap._cur is not None and cap.latest() is not None, 10)
        clip = cap._cur
        assert clip.entry > 0 and 2 <= clip.length <= 3
        assert abs(cap.latest().pts - clip.entry) < 1.0       # first frame comes from the entry point
    finally:
        cap.stop()


def test_only_broken_or_missing_never_crashes(tmp_path):
    root = tmp_path / "bad"
    root.mkdir()
    (root / "x.mp4").write_bytes(os.urandom(10_000))
    (root / "y.mkv").write_bytes(b"")
    cap = _start(root)
    try:
        assert _wait(cap, lambda: cap.error == "no playable videos in folder", 8)
        assert cap.latest() is None
    finally:
        cap.stop()
    cap = _start(tmp_path / "does_not_exist")
    try:
        assert _wait(cap, lambda: cap.error == "folder not found", 3)
        assert cap.status_text() == "folder not found"
    finally:
        cap.stop()


def test_folder_shared_by_grid_cells(services, media_folder):
    from lumina.inputs.live import HUB
    s = services.session
    item = s.media.add_live("folder", str(media_folder), "videos")
    s.media.set_options(item.uid, crossfade=0.5, max_enabled=True, max_min=1.0, max_max=1.0)
    l1, l2 = s.layers.add_layer(), s.layers.add_layer()
    for layer in (l1, l2):
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
    l2.clip_at(0).add_effect("invert")
    key = f"folder:{media_folder}"
    try:
        end = time.time() + 8
        while time.time() < end and not (HUB.capture(key) and HUB.capture(key).latest() is not None):
            pump(services, 0.05)
        cap = HUB.capture(key)
        assert cap is not None and HUB._refs[key] == 2                 # decoded once, used twice
        assert cap.options["crossfade"] == 0.5
        s.media.set_options(item.uid, crossfade=0.2)                    # model change reaches the player
        assert cap.options["crossfade"] == 0.2
        played = set()
        end = time.time() + 4
        while time.time() < end:
            pump(services, 0.05)
            played.add(cap.current_path)
        assert len(played) >= 2
        a = services.engine.read_texture(f"clip:{l1.clip_at(0).uid}")
        b = services.engine.read_texture(f"clip:{l2.clip_at(0).uid}")
        assert a is not None and b is not None and abs(float(a.mean()) - float(b.mean())) > 1
        path = cap.current_path
        s.media.request_action(item.uid, "skip")                        # skip via the model
        end = time.time() + 3
        while time.time() < end and cap.current_path == path:
            pump(services, 0.05)
        assert cap.current_path != path
        # MIDI / OSC targets
        from lumina.control.targets import global_targets, resolve
        assert resolve(s, f"media:{item.uid}:skip").is_action
        t = resolve(s, f"media:{item.uid}:paused")
        t.set_normalized(1.0)
        assert item.options["paused"] is True and cap.paused
        t.set_normalized(0.0)
        assert any(t.address == f"media:{item.uid}:crossfade" for t in global_targets(s))
        # persistence
        data = s.media.to_list()
        entry = next(d for d in data if d["uid"] == item.uid)
        assert entry["kind"] == "folder" and entry["options"]["crossfade"] == 0.2
    finally:
        s.layers.remove(l1.uid)
        s.layers.remove(l2.uid)
        pump(services, 0.2)
        s.media.remove(item.uid)
    assert key not in HUB.running()                                     # released with the last user


def test_gpu_crossfade(services):
    """A frame with mix_from is blended on the GPU: 50 % red over blue = purple; different aspect is fitted."""
    from lumina.media.item import MediaItem
    from lumina.playback.factory import register_source_kind
    from lumina.playback.frames import FrameData
    from lumina.playback.source import MediaSource

    red = np.zeros((90, 160, 4), np.uint8)
    red[..., 0] = 255
    red[..., 3] = 255
    blue = np.zeros((90, 90, 4), np.uint8)          # square: drawn pillar-boxed underneath
    blue[..., 2] = 255
    blue[..., 3] = 255
    frame = FrameData.from_rgba(red)
    frame.mix_from = FrameData.from_rgba(blue)
    frame.mix = 0.5

    class MixSource(MediaSource):
        width, height = 160, 90

        def current_frame(self):
            return frame

    register_source_kind("test_mix", lambda item, **_: MixSource())
    s = services.session
    item = MediaItem(path="test_mix", name="mix", kind="test_mix")
    s.media.add_item(item)
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    try:
        pump(services, 0.3)
        img = services.engine.read_texture(f"clip:{layer.clip_at(0).uid}")
        assert img is not None
        h, w = img.shape[:2]
        mid = img[h // 2, w // 2].astype(int)
        edge = img[h // 2, 2].astype(int)
        assert abs(mid[0] - 128) < 12 and abs(mid[2] - 128) < 12 and mid[1] < 10   # red + blue mixed
        assert edge[0] > 245 and edge[2] < 10 and abs(edge[3] - 128) < 12          # beside the square: half see-through
        assert mid[3] > 250
        frame.mix_from, frame.mix = None, 1.0
        pump(services, 0.2)
        img = services.engine.read_texture(f"clip:{layer.clip_at(0).uid}")
        assert img[h // 2, w // 2][0] > 245 and img[h // 2, w // 2][2] < 10
    finally:
        s.layers.remove(layer.uid)
        s.media.remove(item.uid)
        pump(services, 0.1)


def test_column_switch_keeps_shared_input_running(services, media_folder):
    """Two columns with the same folder player: launching the other column must not restart it."""
    from lumina.inputs.live import HUB
    s = services.session
    item = s.media.add_live("folder", str(media_folder), "videos")
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.set_clip(1, Clip(item.uid))
    layer.trigger(0, transition=False)
    key = f"folder:{media_folder}"
    try:
        end = time.time() + 8
        while time.time() < end and not (HUB.capture(key) and HUB.capture(key).latest() is not None):
            pump(services, 0.05)
        cap = HUB.capture(key)
        played = cap.clips_played
        layer.trigger(1, transition=False)
        pump(services, 0.3)
        layer.trigger(0, transition=False)
        pump(services, 0.3)
        assert HUB.capture(key) is cap and cap._thread is not None      # same running instance
        assert cap.clips_played == played or cap.clips_played == played + 1
    finally:
        s.layers.remove(layer.uid)
        pump(services, 0.2)
        s.media.remove(item.uid)


def test_crossfade_with_changing_sizes_does_not_leak_textures(services):
    """Regression (soak test): a size change of the incoming clip during a cross-fade leaked the aux planes."""
    from lumina.media.item import MediaItem
    from lumina.playback.factory import register_source_kind
    from lumina.playback.frames import FrameData
    from lumina.playback.source import MediaSource
    from lumina.render.gl import LIVE

    def frame(w, h, v):
        arr = np.full((h, w, 4), v, np.uint8)
        return FrameData.from_rgba(arr)

    state = {"i": 0}

    class SwitchingSource(MediaSource):
        def current_frame(self):
            state["i"] += 1
            i = state["i"]
            f = frame(64 + 16 * (i % 3), 36 + 8 * (i % 2), 200)      # incoming clip: new size every frame
            f.mix_from = frame(48 + 8 * (i % 4), 48, 50)              # outgoing clip: other sizes
            f.mix = 0.5
            return f

    register_source_kind("test_switch", lambda item, **_: SwitchingSource())
    s = services.session
    item = MediaItem(path="test_switch", name="switch", kind="test_switch")
    s.media.add_item(item)
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    try:
        pump(services, 0.3)
        before = LIVE["textures"]
        for _ in range(60):
            services.engine.render()
        assert LIVE["textures"] <= before + 2, (before, LIVE["textures"])
    finally:
        s.layers.remove(layer.uid)
        s.media.remove(item.uid)
        pump(services, 0.1)
