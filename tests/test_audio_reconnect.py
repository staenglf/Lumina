"""Audio output and audio-analysis input reconnect after device failures."""

import time

import pytest
from conftest import pump


def _wait(cond, timeout, services=None):
    end = time.time() + timeout
    while time.time() < end and not cond():
        if services is not None:
            pump(services, 0.05)
        else:
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
            time.sleep(0.05)
    return cond()


def test_audio_output_reconnects(qapp):
    from PySide6.QtMultimedia import QMediaDevices
    from lumina.playback.audio_engine import AudioEngine
    if QMediaDevices.defaultAudioOutput().isNull():
        pytest.skip("no audio output device")
    eng = AudioEngine()
    eng.start()
    try:
        assert _wait(lambda: eng.status.startswith("output:"), 5), eng.status
        _wait(lambda: False, 1.5)
        assert eng.reconnects == 0                       # a healthy device is never reopened
        worker = eng._worker
        # device stops (e.g. driver reset)
        eng.run_in_audio_thread(lambda: worker.sink.stop())
        assert _wait(lambda: eng.reconnects == 1 and eng.status.startswith("output:"), 5), eng.status
        # device disappears from the system list (USB interface unplugged)
        eng.run_in_audio_thread(lambda: setattr(worker, "device_id", b"unplugged"))
        assert _wait(lambda: eng.reconnects == 2 and eng.status.startswith("output:"), 5), eng.status
        # still pumping audio after the reconnects
        written = worker._last_write
        assert _wait(lambda: worker._last_write > written, 2)
        _wait(lambda: False, 1.5)
        assert eng.reconnects == 2                       # and stays stable afterwards
    finally:
        eng.shutdown()


def test_audio_input_reconnects(services):
    from PySide6.QtMultimedia import QMediaDevices
    from lumina.audio.analyzer import DEVICE, INTERNAL
    if QMediaDevices.defaultAudioInput().isNull():
        pytest.skip("no audio input device")
    an = services.analyzer
    model = services.session.audio_settings
    model.set(source=DEVICE, device="")
    try:
        assert _wait(lambda: an._source is not None and an.status.startswith("input:"), 5, services)
        pump(services, 1.5)
        assert an.reconnects == 0                        # a healthy device is never reopened
        an._source.stop()                                     # device stops delivering samples
        assert _wait(lambda: an.reconnects == 1 and an._source is not None
                     and an.status.startswith("input:"), 5, services), an.status
        pump(services, 1.5)
        assert an.reconnects == 1
        # chosen device missing -> default input; back to it when it appears again
        model.set(source=DEVICE, device="no-such-input")
        assert _wait(lambda: "using default" in an.status, 3, services)
        assert an._source is not None
    finally:
        model.set(source=INTERNAL)
        pump(services, 0.1)
