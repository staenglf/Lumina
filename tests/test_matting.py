"""Person Cutout: picture/mask pairing, never blocking, failure handling, modes, alpha safety of the effects after
it. A fake network is used except in test_real_model (needs the separate model file)."""

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from conftest import pump

from lumina.ai import matting
from lumina.ai.matting import ERROR, NO_MODEL, RUNNING, MattingService, ModelMissing, frame_to_rgb, input_size
from lumina.clips.clip import Clip
from lumina.effects.base import EffectDefinition, EffectInstance, all_effects, get_effect
from lumina.media.item import MediaItem
from lumina.playback.factory import register_source_kind
from lumina.playback.frames import GRAY, NV12, YUV420, FrameData, next_serial
from lumina.playback.source import MediaSource

W, H = 848, 480
RED, BLUE = (200, 30, 30), (20, 40, 220)


def picture(value=0, person=(300, 500)):
    """Blue background, red 'person' (columns person[0]:person[1]); `value` is coded into the green channel."""
    arr = np.zeros((H, W, 4), np.uint8)
    arr[..., :3], arr[..., 3] = BLUE, 255
    arr[:, person[0]:person[1], :3] = RED
    arr[..., 1] = value
    return FrameData.from_rgba(arr)


class FakeNet:
    """Mask = red pixels. Remembers what it saw; can be slow, fail or hang."""
    device = "fake"

    def __init__(self, delay=0.0):
        self.delay, self.fail, self.hang, self.seen = delay, False, threading.Event(), []
        self.hang.set()

    def __call__(self):            # backend factory
        return self

    def run(self, rgb, state):
        self.hang.wait(20)
        if self.fail:
            raise RuntimeError("device removed")
        time.sleep(self.delay)
        self.seen.append(int(rgb[5, 5, 1]))
        return np.where(rgb[..., 0] > 100, 255, 0).astype(np.uint8), (state or 0) + 1


@pytest.fixture
def make_service(monkeypatch):
    monkeypatch.setattr(matting, "RETRY_DELAYS", (0.05,))
    made = []

    def make(net):
        made.append((MattingService(net), net))
        return made[-1][0]
    yield make
    for service, net in made:
        getattr(net, "hang", threading.Event()).set()
        service.shutdown()


def until(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.005)
    raise AssertionError("timeout")


# ------------------------------------------------------------------------------------------ service
def test_newest_frame_only_pairs_match_and_submit_never_blocks(make_service):
    net = FakeNet(delay=0.06)
    service = make_service(net)
    until(lambda: service.submit("cam", picture()))
    net.seen.clear()
    slowest, results = 0.0, {}
    for i in range(1, 100):
        # the person moves with i, so a mask of another frame would not fit
        frame = picture(i * 2, (i * 4, i * 4 + 200))
        t = time.perf_counter()
        r = service.submit("cam", frame)
        slowest = max(slowest, time.perf_counter() - t)
        if r:
            results[r.mask.serial] = r
        time.sleep(0.01)
    assert slowest < 0.02
    assert len(net.seen) < 40 and net.seen == sorted(net.seen)            # skipped frames, never went back
    assert len(results) > 5
    for r in results.values():
        red = r.frame.planes[0][..., 0] > 100
        assert r.mask.fmt == GRAY and np.mean((r.mask.planes[0] > 127) != red) < 0.005


def test_rate_limit(make_service):
    net = FakeNet()
    service = make_service(net)
    until(lambda: service.submit("cam", picture(), 10))
    start, n = time.perf_counter(), service.runs
    while time.perf_counter() - start < 1.0:
        service.submit("cam", picture(), 10)
        time.sleep(0.005)
    assert 8 <= service.runs - n <= 12


def test_failure_recovers_by_itself(make_service):
    net = FakeNet()
    service = make_service(net)
    until(lambda: service.submit("cam", picture()))
    net.fail = True
    until(lambda: service.submit("cam", picture()) is None and service.state == ERROR)
    assert "device removed" in service.status_text()
    net.fail = False
    assert until(lambda: service.submit("cam", picture())) and service.state == RUNNING


def test_hanging_model_is_not_shown_as_live(make_service, monkeypatch):
    monkeypatch.setattr(matting, "STALE_S", 0.2)
    net = FakeNet()
    service = make_service(net)
    until(lambda: service.submit("cam", picture()))
    net.hang.clear()
    until(lambda: service.submit("cam", picture()) is None)
    assert "not responding" in service.status_text()
    net.hang.set()
    until(lambda: service.submit("cam", picture()))


def test_frozen_camera_keeps_its_last_cutout(make_service, monkeypatch):
    monkeypatch.setattr(matting, "STALE_S", 0.1)
    service, frame = make_service(FakeNet()), picture()
    until(lambda: service.submit("cam", frame))
    time.sleep(0.3)
    assert service.submit("cam", frame).frame is frame


def test_missing_model_is_reported(make_service):
    def factory():
        raise ModelMissing("model file missing: put it there")
    service = make_service(factory)
    until(lambda: service.submit("cam", picture()) is None and service.state == NO_MODEL)
    assert "put it there" in service.status_text()


def test_frame_conversion_and_input_sizes():
    assert input_size(1920, 1080) == (848, 480) and input_size(640, 480) == (640, 480)
    assert input_size(1080, 1920) == (480, 848)
    w, h, pad = 1280, 720, 64                     # padded rows as delivered by decoders
    y = np.full((h, w + pad), 126, np.uint8)
    y[:, w:] = 255
    chroma = np.full((h // 2, w // 2 + pad), 128, np.uint8)
    yuv = FrameData(YUV420, w, h, [y, chroma, chroma], [w + pad, w // 2 + pad, w // 2 + pad], serial=next_serial())
    nv = FrameData(NV12, w, h, [y, np.full((h // 2, w + pad), 128, np.uint8)], [w + pad, (w + pad) // 2],
                   serial=next_serial())
    for frame in (yuv, nv):
        rgb = frame_to_rgb(frame, (848, 480))
        assert rgb.shape == (480, 848, 3) and np.abs(rgb.astype(int) - 128).max() <= 2
    rgb = frame_to_rgb(picture(), (W, H))
    assert tuple(rgb[100, 400]) == (200, 0, 30) and tuple(rgb[100, 100]) == (20, 0, 220)


def test_dark_pictures_are_brightened_for_the_network_only(make_service):
    net = FakeNet()
    service = make_service(net)
    dark = picture()
    dark.planes[0][..., :3] //= 8                    # red 25: the fake network only finds it when brightened
    r = until(lambda: service.submit("cam", dark))
    assert r.mask.planes[0][240, 400] == 255 and r.mask.planes[0][240, 100] == 0
    assert r.frame.planes[0][240, 400, 0] == 25      # the shown picture keeps its brightness
    assert matting.lift_gain(picture().planes[0][..., :3]) == 1.0


# ------------------------------------------------------------------------------------------ rendering
@pytest.fixture
def camera(services, make_service):
    """A live input with adjustable picture; camera.clip() adds a layer with a clip of it."""
    s, engine = services.session, services.engine

    class Camera:
        frame, net, moving = picture(), FakeNet(), True

        def clip(self):
            layer = s.layers.add_layer()
            layer.set_clip(0, Clip(item.uid))
            layer.trigger(0, transition=False)
            layers.append(layer)
            return layer.clip_at(0)

        def cutout(self, **values):
            clip = self.clip()
            fx = clip.add_effect("person_cutout")
            for k, v in {"smoothing": 0.0, **values}.items():
                clip.set_effect_value(fx.uid, k, v)
            return clip, fx

        def image(self, clip, seconds=0.25):
            pump(services, seconds)
            return engine.read_texture(f"clip:{clip.uid}").astype(int)

    cam, layers = Camera(), []

    class Source(MediaSource):
        live, share_key = True, "test_matting:0"

        def current_frame(self):
            if cam.moving:            # a running camera: new serial every time
                f = cam.frame
                cam.frame = FrameData(f.fmt, f.width, f.height, f.planes, f.row_lengths, full_range=True,
                                      serial=next_serial())
            return cam.frame

    register_source_kind("test_matting", lambda item, **_: Source())
    item = MediaItem(path="m", name="m", kind="test_matting")
    s.media.add_item(item)
    old, engine.matting = engine.matting, make_service(cam.net)
    guard, s.flash_guard = s.flash_guard, False
    yield cam
    engine.matting, s.flash_guard = old, guard
    for layer in layers:
        s.layers.remove(layer.uid)
    s.media.remove(item.uid)
    pump(services, 0.1)


INSIDE, OUTSIDE = (240, 400), (240, 100)


def test_modes(camera, services):
    clip, fx = camera.cutout()
    img = camera.image(clip, 0.5)
    assert tuple(img[INSIDE]) == (*(200, 0, 30), 255) and img[OUTSIDE][3] == 0
    clip.set_effect_value(fx.uid, "mode", 1)
    clip.set_effect_value(fx.uid, "color", (0.0, 1.0, 0.0))
    img = camera.image(clip)
    assert tuple(img[INSIDE]) == (0, 255, 0, 255) and img[OUTSIDE][3] == 0
    clip.set_effect_value(fx.uid, "mode", 2)
    widths = []
    for width in (4.0, 16.0):
        clip.set_effect_value(fx.uid, "line_width", width)
        img = camera.image(clip)
        assert img[INSIDE][3] == 0 and img[OUTSIDE][3] == 0 and img[240, 300, 3] > 200
        widths.append((img[240, 200:400, 3] > 127).sum())
    assert abs(widths[0] - 4) <= 2 and abs(widths[1] - 16) <= 3


def test_edge_shift_and_transparency_in_the_mix(camera, services):
    below = camera.clip()
    below.add_effect("invert")
    clip, fx = camera.cutout()
    size = [(camera.image(clip)[240, :, 3] > 127).sum()]
    for shift in (10.0, -10.0):
        clip.set_effect_value(fx.uid, "edge", shift)
        size.append((camera.image(clip)[240, :, 3] > 127).sum())
    assert abs(size[1] - size[0] - 20) <= 3 and abs(size[0] - size[2] - 20) <= 3
    comp = services.engine.read_texture("composition").astype(int)
    h, w = comp.shape[:2]
    assert np.abs(comp[h // 2, w // 8, :3] - (235, 255, 35)).max() <= 3       # inverted background below
    assert np.abs(comp[h // 2, w * 400 // W, :3] - (200, 0, 30)).max() <= 3    # the person above it


def test_smoothing_follows_with_delay_and_settles(camera):
    clip, fx = camera.cutout(smoothing=0.9, softness=1.0, mode=1)
    assert camera.image(clip, 0.5)[INSIDE][3] > 250
    camera.frame = picture(0, (600, 700))
    assert 5 < camera.image(clip, 0.15)[INSIDE][3] < 250        # old place fades instead of jumping
    assert camera.image(clip, 2.5)[INSIDE][3] < 8


def test_leftovers_in_graphics_memory_do_not_punch_holes(camera, monkeypatch):
    """New textures contain whatever was in graphics memory. NaN there once survived the smoothing forever and
    showed up as a grid of holes in the person."""
    from lumina.render import engine as engine_module
    from lumina.render.gl import GL, Framebuffer

    class DirtyFramebuffer(Framebuffer):
        def __init__(self, width, height, *args, internal=GL.GL_RGBA8, **kw):
            super().__init__(width, height, *args, internal=internal, **kw)
            if internal == GL.GL_R16F:
                self.bind()
                GL.glClearBufferfv(GL.GL_COLOR, 0, np.full(4, np.nan, np.float32))

    monkeypatch.setattr(engine_module, "Framebuffer", DirtyFramebuffer)
    clip, _ = camera.cutout(smoothing=0.2)
    img = camera.image(clip, 0.6)
    assert img[:, 310:490, 3].min() == 255 and img[:, :280, 3].max() == 0


def test_other_clips_of_the_camera_stay_live(camera, services):
    plain = camera.clip()
    clip, _ = camera.cutout()
    camera.image(clip)
    camera.net.hang.clear()                       # the network is stuck in a frame ...
    camera.frame = picture(120)
    assert camera.image(plain, 0.2)[OUTSIDE][1] == 120        # ... the plain clip shows the new picture
    img = camera.image(clip, 0.05)
    assert img[INSIDE][1] == 0 and img[OUTSIDE][3] == 0       # the cutout still shows its own matching pair


@pytest.mark.parametrize("choice", [0, 1])
def test_model_failure_shows_original_or_nothing_and_rendering_goes_on(camera, services, choice):
    clip, _ = camera.cutout(on_failure=choice)
    camera.image(clip)
    camera.net.fail = True
    camera.frame = picture(90)
    frames = services.engine._frame
    img = camera.image(clip, 0.4)
    assert services.engine._frame - frames > 5
    if choice == 0:
        assert tuple(img[OUTSIDE]) == (20, 90, 220, 255)
    else:
        assert img[..., 3].max() == 0
    camera.net.fail = False
    img = camera.image(clip, 0.5)
    assert img[OUTSIDE][3] == 0 and img[INSIDE][3] == 255


def test_slow_model_does_not_slow_rendering(camera, services):
    clip, _ = camera.cutout()
    camera.image(clip)

    def worst():
        times = []
        for _ in range(40):
            t = time.perf_counter()
            services.engine.render()
            times.append(time.perf_counter() - t)
        return np.percentile(times, 90)
    fast = worst()
    camera.net.delay = 0.4
    assert worst() < fast + 0.02


def test_no_mask_available_passes_the_picture_through(services):
    img = np.full((90, 160, 4), 200, np.uint8)
    img[..., 3] = 255
    out = services.engine.render_effect_thumbnail(img, [EffectInstance("person_cutout")], (160, 90), (160, 90))
    assert np.array_equal(out, img)


def test_textures_are_released(camera, services):
    from lumina.render.gl import LIVE
    pump(services, 0.2)
    before = dict(LIVE)
    clip, _ = camera.cutout(smoothing=0.5)
    camera.image(clip)
    assert LIVE["textures"] > before["textures"]
    layer = services.session.layers.find_clip(clip.uid)[0]
    layer.remove_clip(0)
    pump(services, 0.3)
    canvas = services.engine._layer_fb.get(layer.uid) is not None       # the layer itself still exists
    assert LIVE["textures"] - before["textures"] <= canvas
    assert LIVE["framebuffers"] - before["framebuffers"] <= canvas


def test_inspector_status(camera, services):
    from lumina.ui.inspector_panel import EffectCard
    clip, fx = camera.cutout()
    camera.image(clip)
    old, EffectCard.live_getter = EffectCard.live_getter, lambda target: target is clip
    try:
        assert "Model:" in EffectCard(clip, fx).matte_status.text()
        assert "live input" in EffectCard(object(), fx).matte_status.text()
    finally:
        EffectCard.live_getter = old


# ------------------------------------------------------------------------------ alpha safety of all effects
AW, AH = 320, 180
YY, XX = np.mgrid[0:AH, 0:AW]


def cut(cx, hidden, alpha=True):
    """Disc-shaped person at cx, soft edge; `hidden` is the colour left in the transparent pixels."""
    a = np.clip((45 - np.hypot(XX - cx, YY - 90)) / 4 + 0.5, 0, 1) if alpha else np.ones((AH, AW))
    arr = np.zeros((AH, AW, 4), np.uint8)
    arr[..., 0], arr[..., 1] = 60 + XX // 2, 90 + YY // 2
    arr[..., 2] = ((XX // 12 + YY // 12) % 2) * 120 + 40
    if alpha:
        arr[a == 0, :3] = hidden
    arr[..., 3] = (a * 255).round()
    return arr


def run_sequence(engine, inst, frames):
    from lumina.render.gl import GL, PingPong, Texture
    assert engine._ctx.makeCurrent(engine._surface)
    states, pp, tex = {}, PingPong(AW, AH), Texture(AW, AH)
    try:
        for state in (GL.GL_BLEND, GL.GL_STENCIL_TEST, GL.GL_SCISSOR_TEST, GL.GL_DEPTH_TEST):
            GL.glDisable(state)
        for k, img in enumerate(frames):
            tex.upload(np.ascontiguousarray(img))
            pp.back.bind()
            prog = engine._convert
            prog.use()
            for name in ("u_flip", "u_mode", "u_premul", "u_tex0"):
                prog.set_int(name, 0)
            tex.bind(0)
            engine._draw_quad()
            pp.swap()
            engine._apply_effects(pp, [inst], states, {"t": 1 + k / 30, "rate": 2.0, "bpm": 120.0, "beat": k / 15})
        pp.front.bind()
        GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
        data = GL.glReadPixels(0, 0, AW, AH, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE)
        return np.frombuffer(data, np.uint8).reshape(AH, AW, 4).astype(float)
    finally:
        for st in states.values():
            st.delete()
        pp.delete()
        tex.delete()
        engine._ctx.doneCurrent()


def variants(defn):
    yield {}
    for p in defn.params:
        if p.kind == "choice":
            yield from ({p.name: i} for i in range(len(p.choices)) if i != p.default)
        elif p.kind == "bool":
            yield {p.name: not p.default}


OPAQUE_BY_DESIGN = [("chroma_key", {"view": 1}), ("auto_mask", {"view": True}),       # matte views
                    ("stingy_sphere", {}), ("stingy_sphere", {"background": 2})]        # black / original background


def test_no_effect_brings_the_cut_out_background_back(services):
    """Moving person; the result must not depend on the colour hidden in the transparent pixels, and
    transparent surroundings must stay transparent."""
    bad = []
    for defn in all_effects():
        for values in variants(defn):
            if (defn.id, values) in OPAQUE_BY_DESIGN:
                continue
            inst = EffectInstance(defn.id, values)
            a, b = (run_sequence(services.engine, inst, [cut(80 + 12 * k, hidden) for k in range(8)])
                    for hidden in ((255, 0, 255), (0, 0, 0)))
            leak = np.abs(a[..., :3] * a[..., 3:] - b[..., :3] * b[..., 3:]).max(-1) / 255
            # bilinear sampling mixes a little hidden colour into hard edges: allow single weak pixels
            if (leak > 24).sum() > 40:
                bad.append((defn.id, values, int((leak > 24).sum()), round(leak.max())))
            if (a[..., 3] > 250).mean() > 0.9:
                bad.append((defn.id, values, "opaque"))
    assert not bad, bad


def test_alpha_fixes_leave_opaque_clips_unchanged(services):
    """The corrected effects against their previous shaders on opaque pictures."""
    import dataclasses
    legacy = json.loads((Path(__file__).parent / "data/effects_before_alpha_fix.json").read_text("utf-8"))
    from lumina.effects import base
    frames = [np.roll(cut(0, 0, alpha=False), 7 * k, axis=1) for k in range(8)]
    try:
        for eid, glsl in legacy.items():
            new = get_effect(eid)
            old: EffectDefinition = dataclasses.replace(new, id=f"legacy.{eid}", glsl=glsl)
            base.register_effect(old, replace=True)
            for values in variants(new):
                a, b = (run_sequence(services.engine, EffectInstance(i, values), frames) for i in (eid, old.id))
                assert np.abs(a - b).max() <= 1, (eid, values)       # 1 = rounding of the last bit
    finally:
        for eid in legacy:
            base._REGISTRY.pop(f"legacy.{eid}", None)


def test_trails_of_a_person_fade_out_completely(services):
    empty = np.zeros((AH, AW, 4), np.uint8)
    out = run_sequence(services.engine, EffectInstance("trails", {"amount": 0.99}), [cut(160, 0)] + [empty] * 270)
    assert out[..., 3].max() == 0


# ------------------------------------------------------------------------------------------ real network
def test_real_model():
    pytest.importorskip("onnxruntime")
    if matting.find_model() is None:
        pytest.skip("model not installed (tools/get_matting_model.py)")
    backend, state = matting.RvmBackend(), None
    for _ in range(3):
        mask, state = backend.run(np.full((480, 848, 3), 90, np.uint8), state)
    assert mask.shape == (480, 848) and mask.dtype == np.uint8 and mask.mean() < 60      # nobody there
