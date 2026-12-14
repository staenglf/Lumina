"""Generate test media (images + container variants) into ./testmedia.

Covers every format the app must support: MP4, MOV, AVI, MKV, PNG, JPG, GIF, WebP
(including animated GIF/WebP and PNG with transparency).

    python tools/make_test_media.py
"""

from __future__ import annotations

import math
import sys
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "testmedia"


def gradient_frame(w, h, t, alpha=False):
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    r = 0.5 + 0.5 * np.sin(x / w * 6.28 + t)
    g = 0.5 + 0.5 * np.sin(y / h * 6.28 + t * 1.3)
    b = 0.5 + 0.5 * np.sin((x + y) / (w + h) * 12.5 - t * 0.7)
    rgb = np.stack([r, g, b], -1)
    # moving white circle
    cx, cy = w * (0.5 + 0.3 * math.cos(t)), h * (0.5 + 0.3 * math.sin(t))
    d = np.hypot(x - cx, y - cy)
    rgb[d < min(w, h) * 0.12] = 1.0
    img = (rgb * 255).astype(np.uint8)
    if alpha:
        a = np.clip(255 - (np.hypot(x - w / 2, y - h / 2) / (min(w, h) / 2)) * 255, 0, 255).astype(np.uint8)
        img = np.dstack([img, a])
    return np.ascontiguousarray(img)


def save_qimage(arr, path, fmt=None, quality=90):
    from PySide6.QtGui import QImage
    h, w = arr.shape[:2]
    qfmt = QImage.Format.Format_RGBA8888 if arr.shape[2] == 4 else QImage.Format.Format_RGB888
    img = QImage(arr.data, w, h, arr.strides[0], qfmt)
    if not img.save(str(path), fmt, quality):
        raise RuntimeError(f"Qt could not write {path}")


def write_animation(path: Path, codec: str, pix_fmt: str, w=320, h=240, frames=24, fps=12):
    with av.open(str(path), "w") as c:
        s = c.add_stream(codec, rate=fps)
        s.width, s.height = w, h
        s.codec_context.pix_fmt = pix_fmt
        for i in range(frames):
            img = gradient_frame(w, h, i / frames * 2 * math.pi)
            f = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format=pix_fmt)
            for pkt in s.encode(f):
                c.mux(pkt)
        for pkt in s.encode(None):
            c.mux(pkt)


def transcode(src: Path, dst: Path, codecs: list[str], seconds=6.0, width=640):
    last_err = None
    for codec in codecs:
        try:
            with av.open(str(src)) as inp, av.open(str(dst), "w") as out:
                vin = inp.streams.video[0]
                rate = vin.average_rate or Fraction(30)
                vout = out.add_stream(codec, rate=rate)
                h = int(vin.codec_context.height * width / vin.codec_context.width) // 2 * 2
                vout.width, vout.height = width, h
                vout.codec_context.pix_fmt = "yuv420p"
                aout = resampler = None
                if inp.streams.audio and dst.suffix != ".avi":  # AVI test clip: video only
                    aout = out.add_stream("aac", rate=48000)
                    aout.codec_context.layout = "stereo"
                    resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000, frame_size=1024)
                streams = [vin] + ([inp.streams.audio[0]] if aout else [])
                for frame in inp.decode(*streams):
                    if frame.time is not None and frame.time > seconds:
                        break
                    if isinstance(frame, av.VideoFrame):
                        # fresh frame: decoder metadata (pict_type, time_base) can upset some encoders
                        rgb = frame.to_ndarray(width=width, height=h, format="rgb24")
                        frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")
                        for pkt in vout.encode(frame):
                            out.mux(pkt)
                    elif aout is not None:
                        frame.pts = None
                        for rf in resampler.resample(frame):
                            rf.pts = None
                            for pkt in aout.encode(rf):
                                out.mux(pkt)
                for pkt in vout.encode(None):
                    out.mux(pkt)
                if aout:
                    for pkt in aout.encode(None):
                        out.mux(pkt)
            return codec
        except Exception as exc:  # noqa: BLE001
            print(f"  {codec} failed for {dst.name}: {exc}")
            last_err = exc
            dst.unlink(missing_ok=True)
    raise RuntimeError(f"no encoder worked for {dst.name}: {last_err}")


def main():
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # noqa: F841 (Qt image plugins)
    OUT.mkdir(exist_ok=True)
    save_qimage(gradient_frame(1280, 720, 0.5, alpha=True), OUT / "alpha_gradient.png")
    save_qimage(gradient_frame(1920, 1080, 2.0), OUT / "pattern.jpg", "JPG", 92)
    save_qimage(gradient_frame(1024, 768, 4.0), OUT / "still.webp", "WEBP", 90)
    write_animation(OUT / "animated.gif", "gif", "rgb8")
    print("images ok")
    try:
        write_animation(OUT / "animated.webp", "libwebp_anim", "yuv420p")
        print("animated webp ok")
    except Exception as exc:  # noqa: BLE001
        print("animated webp skipped:", exc)

    videos = sorted(ROOT.glob("*.mp4"), key=lambda p: p.stat().st_size)
    if not videos:
        print("no source mp4 in project root; skipping container variants")
        return
    src = videos[0]
    for dst, codecs in ((OUT / "clip.mov", ["libx264", "h264", "mpeg4"]),
                        (OUT / "clip.avi", ["mpeg4", "mjpeg"]),
                        (OUT / "clip.mkv", ["libx264", "libvpx-vp9", "mpeg4"])):
        print(dst.name, "->", transcode(src, dst, codecs))


if __name__ == "__main__":
    main()
