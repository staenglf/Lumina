"""Every supported format must import, open as a source and deliver frames."""

import time

import pytest

from lumina.media.probe import probe
from lumina.playback.factory import create_source

EXPECTED = ["alpha_gradient.png", "pattern.jpg", "still.webp", "animated.gif", "animated.webp",
            "clip.mov", "clip.avi", "clip.mkv"]


@pytest.mark.parametrize("name", EXPECTED)
def test_format(name, testmedia, qapp):
    path = testmedia / name
    if not path.exists():
        pytest.skip(f"{name} not generated")
    item = probe(path)
    assert item.ok, item.error
    assert item.width > 0 and item.height > 0
    if name.startswith("animated"):
        assert item.animated
    src = create_source(item, with_audio=False)
    try:
        src.play()
        frame, deadline = None, time.time() + 5
        while frame is None and time.time() < deadline:
            frame = src.current_frame()
            time.sleep(0.01)
        assert frame is not None
        assert (frame.width, frame.height) == (item.width, item.height)
        if name == "alpha_gradient.png":
            assert frame.fmt == "rgba" and frame.planes[0][0, 0, 3] < 50  # transparent corner
    finally:
        src.close()


def test_thumbnails(testmedia, qapp):
    from lumina.media.thumbnails import image_thumbnails, video_thumbnails
    assert len(video_thumbnails(str(testmedia / "clip.mkv"))) == 1          # one still per video
    assert len(video_thumbnails(str(testmedia / "clip.mkv"), count=4)) >= 4
    assert len(image_thumbnails(str(testmedia / "animated.gif"))) == 1
    assert len(image_thumbnails(str(testmedia / "animated.gif"), max_frames=12)) > 1
