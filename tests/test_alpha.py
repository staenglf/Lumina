"""Videos with an alpha channel: decoding (VP8 / VP9 / ProRes 4444 / QuickTime Animation), compositing over a
lower layer, folder player cross-fade between transparent clips, blur without dark fringes."""

import time
from fractions import Fraction

import av
import numpy as np
import pytest
from conftest import pump

from lumina.clips.clip import Clip
from lumina.media.item import MediaItem
from lumina.playback.factory import register_source_kind
from lumina.playback.frames import RGBA, YUV420, FrameData
from lumina.playback.source import MediaSource
from lumina.playback.video_source import VideoFileSource

W, H, FRAMES = 320, 180, 15
ALPHAS = (0, 64, 128, 191, 255)          # five vertical bars
XS = [W // 10 + i * W // 5 for i in range(5)]
ORANGE, GREEN, BLUE = (220, 90, 30), (40, 200, 90), (0, 120, 200)
FORMATS = {"vp9": ("libvpx-vp9", "yuva420p", "webm"), "vp8": ("libvpx", "yuva420p", "webm"),
           "prores4444": ("prores_ks", "yuva444p10le", "mov"), "qtrle": ("qtrle", "argb", "mov")}


def bars(color, alphas=ALPHAS, w=W, h=H):
    arr = np.zeros((h, w, 4), np.uint8)
    arr[..., :3] = color
    for i, a in enumerate(alphas):
        arr[:, i * w // 5:(i + 1) * w // 5, 3] = a
    return arr


def over(color, alphas, base=BLUE):
    a = np.array(alphas, float)[:, None] / 255
    return np.array(color, float) * a + np.array(base, float) * (1 - a)


def write_clip(path, codec, pix_fmt, arr, alpha_tag=True):
    with av.open(str(path), "w") as out:
        st = out.add_stream(codec, rate=30)
        cc = st.codec_context
        cc.width, cc.height, cc.pix_fmt = arr.shape[1], arr.shape[0], pix_fmt
        st.time_base = Fraction(1, 30)
        if codec.startswith("libvpx"):
            cc.bit_rate = 2_000_000
            cc.options = {"auto-alt-ref": "0", "deadline": "realtime", "cpu-used": "5"}
            if alpha_tag:
                st.metadata["alpha_mode"] = "1"
        for i in range(FRAMES):
            frame = av.VideoFrame.from_ndarray(arr, format="rgba").reformat(format=pix_fmt)
            frame.pts, frame.time_base = i, Fraction(1, 30)
            out.mux(st.encode(frame))
        out.mux(st.encode(None))
    return path


def wait_frame(src, cond=lambda f: True, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        f = src.current_frame()
        if f is not None and cond(f):
            return f
        time.sleep(0.005)
    raise AssertionError(f"no matching frame ({src.error})")


def frame_alphas(frame):
    assert frame.fmt == RGBA, f"alpha channel lost ({frame.fmt})"
    return [int(frame.planes[0][H // 2, x, 3]) for x in XS]


@pytest.mark.parametrize("name", FORMATS)
def test_alpha_survives_decoding_loop_and_seek(tmp_path, name):
    codec, pix_fmt, ext = FORMATS[name]
    src = VideoFileSource(str(write_clip(tmp_path / f"a.{ext}", codec, pix_fmt, bars(ORANGE))), loop=True)
    try:
        assert np.allclose(frame_alphas(wait_frame(src)), ALPHAS, atol=4)
        src.play()
        looped = wait_frame(src, lambda f: f.pts > 1.2)              # third pass of the 0.5 s clip
        assert np.allclose(frame_alphas(looped), ALPHAS, atol=4)
        src.pause()
        serial = looped.serial
        src.seek(0.2)
        sought = wait_frame(src, lambda f: f.serial > serial and 0.15 < f.pts < 0.3)
        assert np.allclose(frame_alphas(sought), ALPHAS, atol=4)
        assert src.error is None
    finally:
        src.close()


def test_vp9_without_alpha_keeps_the_fast_decoder(tmp_path):
    src = VideoFileSource(str(write_clip(tmp_path / "o.webm", "libvpx-vp9", "yuv420p", bars(ORANGE), False)))
    try:
        assert src._alpha_cc is None and wait_frame(src).fmt == YUV420
    finally:
        src.close()


def test_missing_libvpx_falls_back_to_opaque(tmp_path, monkeypatch):
    from lumina.playback import video_source
    path = write_clip(tmp_path / "a.webm", "libvpx-vp9", "yuva420p", bars(ORANGE))
    monkeypatch.setattr(video_source, "ALPHA_DECODERS", {"vp9": "no-such-decoder"})
    src = VideoFileSource(str(path))
    try:
        assert src._alpha_cc is None and wait_frame(src).fmt == YUV420
    finally:
        src.close()


@pytest.fixture
def stage(services):
    """Composition with a solid lower layer; show(frame or path) puts a clip above it."""
    s = services.session
    guard, s.flash_guard = s.flash_guard, False
    current = {}

    class StillSource(MediaSource):
        def __init__(self, item):
            super().__init__()
            self.key = item.path

        def current_frame(self):
            return current[self.key]

    register_source_kind("test_alpha", lambda item, **_: StillSource(item))
    layers, items = [], []

    def show(content):
        if isinstance(content, FrameData):
            item = MediaItem(path=f"alpha{len(items)}", name="still", kind="test_alpha")
            current[item.path] = content
            s.media.add_item(item)
        else:
            [item] = s.media.import_files([content])
        layer = s.layers.add_layer()
        layer.set_clip(0, Clip(item.uid))
        layer.trigger(0, transition=False)
        layers.append(layer)
        items.append(item)
        return layer.clip_at(0)

    def solid(color):
        arr = np.full((H, W, 4), 255, np.uint8)
        arr[..., :3] = color
        return show(FrameData.from_rgba(arr))

    def picture(which="composition"):
        pump(services, 0.3)
        return services.engine.read_texture(which)[..., :3].astype(float)

    show.solid, show.picture = solid, picture
    yield show
    for layer in layers:
        s.layers.remove(layer.uid)
    for item in items:
        s.media.remove(item.uid)
    s.flash_guard = guard
    pump(services, 0.1)


def at_bars(img):
    h, w = img.shape[:2]
    return np.array([img[h // 2, x * w // W] for x in XS])


def test_vp9_alpha_shows_the_layer_below(stage, tmp_path):
    stage.solid(BLUE)
    stage(write_clip(tmp_path / "a.webm", "libvpx-vp9", "yuva420p", bars((255, 255, 255))))
    pic = stage.picture()
    assert np.abs(at_bars(pic) - over((255, 255, 255), ALPHAS)).max() < 8


@pytest.mark.parametrize("mix", [0.25, 0.5, 0.75])
def test_folder_crossfade_of_transparent_clips(stage, mix):
    frame = FrameData.from_rgba(bars(ORANGE))
    frame.mix_from, frame.mix = FrameData.from_rgba(bars(GREEN, ALPHAS[::-1])), mix
    stage.solid(BLUE)
    stage(frame)
    # both clips composited on their own, then mixed by weight
    expected = mix * over(ORANGE, ALPHAS) + (1 - mix) * over(GREEN, ALPHAS[::-1])
    assert np.abs(at_bars(stage.picture()) - expected).max() < 5


def test_folder_crossfade_other_aspect_has_no_black_bars(stage):
    frame = FrameData.from_rgba(bars(ORANGE, (0,) * 5))              # fully transparent wide clip
    frame.mix_from, frame.mix = FrameData.from_rgba(bars(GREEN, (255,) * 5, H, H)), 0.5
    stage.solid(BLUE)
    stage(frame)
    got = at_bars(stage.picture())
    assert np.abs(got[0] - BLUE).max() < 3 and np.abs(got[4] - BLUE).max() < 3      # beside the square clip
    assert np.abs(got[2] - (np.array(GREEN) + BLUE) / 2).max() < 5


def test_blur_has_no_dark_fringe(stage):
    arr = np.zeros((H, W, 4), np.uint8)                             # white box, black where transparent
    arr[50:130, 100:220] = 255
    stage.solid((255, 255, 255))
    clip = stage(FrameData.from_rgba(arr))
    fx = clip.add_effect("blur")
    clip.set_effect_value(fx.uid, "radius", 30.0)
    # white over white stays white (old, unweighted blur: 191; bilinear sampling costs a few steps at a hard edge)
    assert stage.picture().min() > 240
