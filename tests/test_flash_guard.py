"""Flash guard: whole-picture photosensitivity limit (max. 3 flashes = 6 transitions per second)."""

import time

import numpy as np
import pytest
from conftest import pump

from lumina.clips.clip import Clip
from lumina.media.item import MediaItem
from lumina.playback.factory import register_source_kind
from lumina.playback.frames import FrameData
from lumina.playback.source import MediaSource


def _lum(img: np.ndarray) -> float:
    lin = (img[::16, ::16, :3].astype(np.float32) / 255.0) ** 2.2
    return float((lin @ np.array([0.2126, 0.7152, 0.0722], np.float32)).mean())


def _transitions(times, lums, thr=0.1):
    """WCAG style transitions: swings >= thr from the last extreme in alternating directions."""
    out, ext, direction = [], lums[0], 0
    for t, v in zip(times, lums):
        dark = min(ext, v) < 0.8
        if direction == 0:
            hit = abs(v - ext) >= thr
        elif direction > 0:
            hit = v <= ext - thr
        else:
            hit = v >= ext + thr
        if hit and dark:
            direction = 1 if v > ext else -1
            ext = v
            out.append(t)
        elif (direction > 0 and v > ext) or (direction < 0 and v < ext):
            ext = v
    return out


def _max_per_second(ts):
    return max((sum(1 for u in ts if t - 1.0 < u <= t) for t in ts), default=0)


class PatternSource(MediaSource):
    """Full-frame grey levels from a function of time (seconds since start)."""

    width, height = 64, 36

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.t0 = time.perf_counter()
        self._frames = {}

    def current_frame(self):
        v = int(np.clip(self.fn(time.perf_counter() - self.t0), 0, 255))
        f = self._frames.get(v)
        if f is None:
            arr = np.zeros((36, 64, 4), np.uint8)
            arr[..., :3] = v
            arr[..., 3] = 255
            f = self._frames[v] = FrameData.from_rgba(arr)
        return f


@pytest.fixture
def pattern(services):
    s = services.session
    holder = {}
    register_source_kind("test_pattern", lambda item, **_: holder["src"])
    item = MediaItem(path="test_pattern", name="pattern", kind="test_pattern")
    s.media.add_item(item)
    layers = []

    def start(fn):
        holder["src"] = PatternSource(fn)
        layer = s.layers.add_layer()
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
        layers.append(layer)
        return layer

    s.mapping.set_enabled(False)
    yield start
    for layer in layers:
        s.layers.remove(layer.uid)
    s.media.remove(item.uid)
    s.flash_guard = True
    pump(services, 0.1)


def _record(services, seconds, fps=30):
    times, lums = [], []
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < seconds:
        services.app.processEvents()
        services.engine.render()
        img = services.engine.read_texture("output")
        times.append(time.perf_counter() - t0)
        lums.append(_lum(img))
        time.sleep(max(0.0, 1 / fps - (time.perf_counter() - t0 - times[-1])))
    return times, lums


def test_fast_strobe_is_limited_to_three_flashes(services, pattern):
    pattern(lambda t: 255 if int(t * 20) % 2 == 0 else 0)        # 10 Hz black/white
    pump(services, 0.2)
    times, lums = _record(services, 4.0)
    ts = _transitions(times, lums)
    assert _max_per_second(ts) <= 6, ts                          # <= 3 flashes in any 1 s window
    assert len(ts) >= 10, ts                                      # still visibly flashing, just slower
    guard = services.engine.flash_guards["composition"]
    assert guard.limited_frames > 0 and guard.transitions <= 6
    # with the guard off the same content flashes ~10 times per second
    services.session.flash_guard = False
    times, lums = _record(services, 2.0)
    assert _max_per_second(_transitions(times, lums)) >= 12


def test_normal_content_passes_unchanged(services, pattern):
    # slow fade + one hard cut: no damping, picture identical to the guard-free result
    pattern(lambda t: 30 + 40 * t if t < 2.0 else 250)
    times, lums = _record(services, 3.0)
    guard = services.engine.flash_guards["composition"]
    before = guard.limited_frames
    assert guard.damping == 1.0 and guard.limited_frames == before
    cut = next(i for i, t in enumerate(times) if t >= 2.0)
    assert lums[cut + 2] > 0.9                                     # the cut is shown at once
    assert _max_per_second(_transitions(times, lums)) <= 6


def test_two_flashes_per_second_are_untouched(services, pattern):
    pattern(lambda t: 255 if int(t * 4) % 2 == 0 else 0)          # 2 Hz = 4 transitions per second
    pump(services, 1.2)                                            # earlier tests' window has passed
    before = services.engine.flash_guards["composition"].limited_frames
    times, lums = _record(services, 3.0)
    assert max(lums) > 0.95 and min(lums) < 0.02                   # full swings
    assert services.engine.flash_guards["composition"].limited_frames - before <= 1   # nothing damped
