import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _videos():
    return sorted(ROOT.glob("*.mp4")) + sorted((ROOT / "testmedia").glob("*.*"))


@pytest.fixture(scope="session")
def sample_video() -> Path:
    vids = sorted(ROOT.glob("*.mp4"), key=lambda p: p.stat().st_size)
    if not vids:
        pytest.skip("no test video in project root")
    return vids[0]


@pytest.fixture(scope="session")
def testmedia() -> Path:
    path = ROOT / "testmedia"
    if not path.exists():
        pytest.skip("run tools/make_test_media.py first")
    return path


@pytest.fixture(scope="session")
def qapp():
    from lumina.app import configure_opengl
    configure_opengl()
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(scope="session")
def services(qapp):
    """A running Services instance (offscreen GL context, no audio); render manually with pump()."""
    from lumina.app import Services, init_effects
    init_effects()
    s = Services(audio=False)
    assert s.start()
    s.engine.stop()
    s.app = qapp
    yield s
    s.shutdown()


def pump(services, seconds=0.5):
    import time
    end = time.time() + seconds
    while time.time() < end:
        services.app.processEvents()
        services.engine.render()
        time.sleep(0.01)
