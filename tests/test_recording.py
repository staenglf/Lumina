"""Recording: real files are written with correct duration/size, pause works, several sources at once."""

import time

import av
import pytest
from conftest import pump

from lumina.capture.recorder import encoder_works
from lumina.clips.clip import Clip


def _duration(path):
    with av.open(path) as c:
        s = c.streams.video[0]
        frames = sum(1 for _ in c.decode(s))
        return frames, s.codec_context.width, s.codec_context.height, s.average_rate


@pytest.fixture()
def scene(services, testmedia):
    s = services.session
    s.mapping.set_enabled(False)
    s.set_composition_size(640, 360)
    [item] = s.media.import_files([testmedia / "pattern.jpg"])
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    pump(services, 0.2)
    yield layer
    s.layers.remove(layer.uid)
    s.set_composition_size(1920, 1080)


@pytest.mark.parametrize("encoder", ["libx264", "h264_qsv"])
def test_record_mp4_with_pause(services, scene, tmp_path, encoder):
    if not encoder_works(encoder):
        pytest.skip(f"{encoder} not available")
    rec = services.recorder
    services.session.recording.set(folder=str(tmp_path), sources=["composition", f"layer:{scene.uid}"],
                                   format="MP4 (H.264)", fps=30.0, width=0, height=0, encoder=encoder)
    paths = rec.start()
    assert len(paths) == 2 and rec.wait_started() and rec.state == "recording"
    pump(services, 1.0)
    rec.pause()
    pump(services, 0.6)                    # not recorded
    rec.resume()
    pump(services, 1.0)
    written = rec.stop()
    assert rec.state == "idle" and not rec.last_error
    for path in written:
        frames, w, h, rate = _duration(path)
        assert (w, h) == (640, 360) and rate == 30
        assert 50 <= frames <= 70, frames  # ~2.0 s of recording, the 0.6 s pause excluded


def test_record_scaled_mkv(services, scene, tmp_path):
    rec = services.recorder
    services.session.recording.set(folder=str(tmp_path), sources=["output"], format="MKV (H.264)",
                                   fps=25.0, width=320, height=180, encoder="libx264")
    rec.start()
    assert rec.wait_started()
    pump(services, 0.8)
    [path] = rec.stop()
    frames, w, h, rate = _duration(path)
    assert (w, h) == (320, 180) and rate == 25 and 15 <= frames <= 25
    assert path.endswith(".mkv")


def test_record_prores(services, scene, tmp_path):
    rec = services.recorder
    services.session.recording.set(folder=str(tmp_path), sources=["composition"], format="MOV (ProRes 422)",
                                   fps=30.0, width=0, height=0)
    rec.start()
    assert rec.wait_started()
    pump(services, 0.5)
    [path] = rec.stop()
    assert not rec.last_error, rec.last_error
    with av.open(path) as c:
        assert c.streams.video[0].codec_context.name == "prores"


def test_recording_with_audio(tmp_path):
    """Video + AAC audio from the mix are muxed with matching durations."""
    import numpy as np
    from lumina.capture.recorder import RecordSettings, Recording
    cfg = RecordSettings(folder=str(tmp_path), format="MP4 (H.264)", encoder="libx264", audio=True)
    rec = Recording(str(tmp_path / "a.mp4"), "composition", cfg, 30.0, (320, 180))
    assert rec.ready.wait(10)
    t0 = time.perf_counter()
    frame = np.zeros((180, 320, 4), np.uint8)
    frame[..., 0] = 200
    tone = (0.3 * np.sin(2 * np.pi * 440 * np.arange(1600) / 48000)).astype(np.float32)
    block = np.stack([tone, tone], axis=1)
    for i in range(60):                                   # 2 s
        rec.push_video(frame, t0 + i / 30.0)
        rec.push_audio(block)                             # 1600 samples = 1/30 s
        time.sleep(0.002)
    rec.stop()
    assert not rec.error, rec.error
    with av.open(str(tmp_path / "a.mp4")) as c:
        assert len(c.streams.audio) == 1 and c.streams.audio[0].codec_context.name == "aac"
        assert sum(1 for _ in c.decode(video=0)) == 60
        a_dur = float(c.streams.audio[0].duration * c.streams.audio[0].time_base)
        assert 1.9 <= a_dur <= 2.1, a_dur


def test_recording_colours_gpu_nv12(services, tmp_path):
    """The GPU NV12 conversion (BT.709 limited, tagged) decodes back to the rendered colours."""
    import numpy as np
    from conftest import pump
    from lumina.clips.clip import Clip
    s = services.session
    s.clear()
    img = np.zeros((360, 640, 4), np.uint8)
    img[..., 3] = 255
    img[:, :213, 0] = 230                 # red, green, blue thirds
    img[:, 213:426, 1] = 200
    img[:, 426:, 2] = 180
    img[:60, :, :3] = 255                 # white strip at the top: catches vertical flips
    path = tmp_path / "bars.png"
    from PySide6.QtGui import QImage
    QImage(img.data, 640, 360, 640 * 4, QImage.Format.Format_RGBA8888).save(str(path))
    [item] = s.media.import_files([str(path)])
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(item.uid))
    layer.trigger(0, transition=False)
    s.recording.set(folder=str(tmp_path), name="bars", sources=["composition"], format="MP4 (H.264)",
                    quality="High", fps=30.0, width=640, height=360, audio=False, encoder="libx264")
    rec = services.recorder
    rec.start()
    assert rec.wait_started(15)
    pump(services, 1.0)
    paths = rec.stop()
    assert paths
    with av.open(paths[0]) as c:
        cc = c.streams.video[0].codec_context
        assert cc.pix_fmt in ("yuv420p", "nv12")
        frames = [f for f in c.decode(video=0)]
        assert len(frames) >= 10
        rgb = frames[-1].to_ndarray(format="rgb24", interpolation=None)
    # swscale honours the BT.709 tag only via the frame colorspace -> use frame metadata
    assert frames[-1].colorspace == 1
    for x, expect in ((100, (230, 0, 0)), (320, (0, 200, 0)), (540, (0, 0, 180))):
        got = rgb[180, x].astype(int)
        assert np.abs(got - expect).max() <= 12, (x, got, expect)
    assert rgb[20, 320].min() >= 240 and rgb[340, 320].max() <= 210, (rgb[20, 320], rgb[340, 320])
