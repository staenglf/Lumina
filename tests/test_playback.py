import time

import numpy as np

from lumina.playback.audio_buffer import AudioBuffer, SAMPLE_RATE
from lumina.playback.frames import YUV420
from lumina.playback.video_source import VideoFileSource


def test_audio_buffer_read_alignment():
    buf = AudioBuffer()
    data = np.arange(SAMPLE_RATE * 2, dtype=np.float32).reshape(-1, 2)  # 0.5 s
    buf.push(1.0, data)
    out = buf.read(1.25, 10)
    start = int(0.25 * SAMPLE_RATE)
    assert np.array_equal(out, data[start:start + 10])
    # reading before the chunk yields leading silence
    out = buf.read(1.0 - 5 / SAMPLE_RATE, 10)
    assert np.all(out[:5] == 0) and np.array_equal(out[5:], data[:5])


def test_video_source_decodes_and_loops(sample_video):
    src = VideoFileSource(str(sample_video), loop=True)
    try:
        assert src.width > 0 and src.height > 0
        src.play()
        deadline = time.time() + 10
        frame = None
        while frame is None and time.time() < deadline:
            frame = src.current_frame()
            time.sleep(0.01)
        assert frame is not None and frame.fmt == YUV420
        assert frame.planes[0].shape[0] == frame.height
        # seek near the end and verify the timeline continues past the duration (loop)
        dur = src.duration
        src.seek(max(dur - 0.3, 0))
        t_end = time.time() + 3
        last = None
        while time.time() < t_end:
            f = src.current_frame()
            if f is not None:
                last = f
            time.sleep(0.01)
        assert src.error is None
        assert last is not None and last.pts > dur, f"no loop: pts={last.pts} dur={dur}"
        assert src.position() < dur
        assert src.audio is not None and src.audio.ahead(src.timeline_position()) > 0
    finally:
        src.close()


def test_video_source_no_loop_finishes(sample_video):
    src = VideoFileSource(str(sample_video), loop=False, with_audio=False)
    try:
        src.play()
        src.seek(max(src.duration - 0.2, 0))
        deadline = time.time() + 4
        while not src.finished and time.time() < deadline:
            src.current_frame()
            time.sleep(0.01)
        assert src.finished
        assert not src.playing
    finally:
        src.close()
