"""Audio analysis, MIDI/OSC control and their persistence."""

import time

import numpy as np
import pytest

from lumina.audio.analyzer import AudioAnalyzer, AudioSettingsModel
from lumina.clips.clip import Clip
from lumina.control.manager import MIDI, OSC, ControlManager, ControlMapping, midi_key
from lumina.modulation.engine import ModulationEngine
from lumina.modulation.model import ModulationModel
from lumina.session import Session
from lumina.sync.clock import BeatClock


def _tone(freq, seconds=0.1, amp=0.5, sr=48000):
    t = np.arange(int(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _levels_for(analyzer, signal, repeats=20):
    lv = None
    for _ in range(repeats):
        analyzer.feed(signal)
        analyzer._last_calc = 0
        lv = analyzer.levels()
    return lv


def test_audio_bands(qapp):
    model = AudioSettingsModel()
    model.set(auto_gain=False)
    a = AudioAnalyzer(model)
    bass = _levels_for(a, _tone(80))
    assert bass["bass"] > 0.7 and bass["mid"] < 0.5 and bass["high"] < 0.3
    a2 = AudioAnalyzer(model)
    mid = _levels_for(a2, _tone(1000))
    assert mid["mid"] > 0.7 and mid["bass"] < 0.5
    a3 = AudioAnalyzer(model)
    hi = _levels_for(a3, _tone(8000))
    assert hi["high"] > 0.7 and hi["bass"] < 0.3
    assert hi["volume"] > 0.5
    # silence -> zero (after the release)
    a3._last_feed = 0
    for _ in range(100):
        a3._last_calc = 0
        a3._last_t -= 0.02
        quiet = a3.levels()
    assert quiet["high"] < 0.05


def test_audio_onset_beat(qapp):
    model = AudioSettingsModel()
    a = AudioAnalyzer(model)
    silence = np.zeros(2400, np.float32)
    kick = _tone(60, 0.05, 0.9)
    beats = 0
    for i in range(40):
        a.feed(kick if i % 10 == 0 else silence)
        a._last_calc = 0
        a._last_t -= 0.05
        a._beat_time -= 0.25
        if a.levels()["beat"] > 0.9:
            beats += 1
    assert beats >= 3


def test_audio_drives_modulation(qapp):
    model = AudioSettingsModel()
    model.set(auto_gain=False)
    a = AudioAnalyzer(model)
    mm = ModulationModel()
    eng = ModulationEngine(mm, BeatClock(), a)
    from lumina.modulation.model import Modulator
    mm.add(Modulator("fx:x:amount", "audio.bass", mode="range", min=0.0, max=1.0, smoothing=0.0))
    for _ in range(10):
        a.feed(_tone(80))
        a._last_calc = 0
        eng.update(time.perf_counter())
    from lumina.core.params import FloatParam
    assert eng.apply("fx:x:amount", 0.0, FloatParam("amount", "A", 0.0)) > 0.6


def test_midi_mapping_and_learn(qapp):
    s = Session()
    layer = s.layers.add_layer()
    layer.set_clip(0, Clip(None))
    layer.set_clip(1, Clip(None))
    mm = ModulationModel()
    mod = ModulationEngine(mm, s.clock)
    cm = ControlManager(s, mod)
    assert midi_key([0xB0, 7, 127]) == ("cc/1/7", 1.0)
    assert midi_key([0x91, 60, 0])[0] == "note/2/60"
    # learn: CC 7 -> layer opacity
    cm.start_learn(f"layer:{layer.uid}:opacity")
    cm.inject_midi([0xB0, 7, 100])
    cm.process()
    assert len(s.control.mappings) == 1 and not cm.learn_target
    cm.inject_midi([0xB0, 7, 32])
    cm.process()
    assert layer.opacity == pytest.approx(32 / 127, abs=1e-3)
    # modulation source sees the controller immediately
    assert mod.control_value("midi:cc/1/7") == pytest.approx(32 / 127)
    # note -> clip launch (trigger on note on only)
    s.control.add_mapping(ControlMapping(MIDI, "note/1/36", f"layer:{layer.uid}:launch:1", "trigger"))
    cm.inject_midi([0x90, 36, 100])
    cm.inject_midi([0x80, 36, 0])
    cm.process()
    assert layer.active_column == 1
    # note -> toggle visible
    s.control.add_mapping(ControlMapping(MIDI, "note/1/37", f"layer:{layer.uid}:visible", "toggle"))
    cm.inject_midi([0x90, 37, 127]); cm.inject_midi([0x80, 37, 0]); cm.process()
    assert layer.visible is False
    cm.inject_midi([0x90, 37, 127]); cm.process()
    assert layer.visible is True
    # crossfader + tap via global addresses, inverted range
    s.control.add_mapping(ControlMapping(MIDI, "cc/1/1", "global:crossfader", invert=True))
    cm.inject_midi([0xB0, 1, 127]); cm.process()
    assert s.crossfader.position == pytest.approx(0.0)
    cm.shutdown()


def test_osc_loopback(qapp):
    from pythonosc.udp_client import SimpleUDPClient
    s = Session()
    l1 = s.layers.add_layer()
    l2 = s.layers.add_layer()
    for col in range(3):
        l1.set_clip(col, Clip(None))
        l2.set_clip(col, Clip(None))
    cm = ControlManager(s)
    port = 47123
    s.control.set(osc_enabled=True, osc_in_port=port, midi_enabled=False)
    assert cm.osc.listening_port == port, cm.osc.error
    client = SimpleUDPClient("127.0.0.1", port)
    client.send_message("/lumina/layer/2/opacity", 0.25)
    client.send_message("/lumina/column/3/launch", 1)
    client.send_message("/lumina/bpm", 133.0)
    client.send_message("/lumina/crossfader", 0.75)
    client.send_message("/lumina/param", [f"layer:{l1.uid}:volume", 0.5])
    client.send_message("/my/custom/fader", 0.4)
    deadline = time.time() + 3
    while time.time() < deadline and cm.osc.received < 6:
        qapp.processEvents()
        time.sleep(0.01)
    cm.process()
    assert l2.opacity == pytest.approx(0.25)
    assert l1.active_column == 2 and l2.active_column == 2
    assert s.clock.bpm == pytest.approx(133.0)
    assert s.crossfader.position == pytest.approx(0.75)
    assert l1.volume == pytest.approx(0.5)
    # learn a custom address
    cm.start_learn(f"layer:{l1.uid}:opacity")
    client.send_message("/my/custom/fader", 0.3)
    deadline = time.time() + 3
    while time.time() < deadline and cm.learn_target:
        time.sleep(0.01)
        cm.process()
    m = s.control.mappings[-1]
    assert m.source == OSC and m.key == "/my/custom/fader"
    client.send_message("/my/custom/fader", 0.6)
    deadline = time.time() + 3
    while time.time() < deadline and abs(l1.opacity - 0.6) > 1e-3:
        time.sleep(0.01)
        cm.process()
    assert l1.opacity == pytest.approx(0.6)
    s.control.set(osc_enabled=False)
    assert cm.osc.listening_port is None
    cm.shutdown()


def test_osc_output_feedback(qapp):
    from pythonosc.dispatcher import Dispatcher
    from pythonosc.osc_server import BlockingOSCUDPServer
    import threading
    got = {}
    disp = Dispatcher()
    disp.set_default_handler(lambda addr, *a: got.__setitem__(addr, a))
    server = BlockingOSCUDPServer(("127.0.0.1", 47124), disp)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    s = Session()
    s.layers.add_layer()
    cm = ControlManager(s)
    s.control.set(osc_out_enabled=True, osc_out_port=47124, midi_enabled=False)
    s.crossfader.set("position", 0.5)
    deadline = time.time() + 2
    while time.time() < deadline and "/lumina/crossfader" not in got:
        qapp.processEvents()
        time.sleep(0.01)
    server.shutdown()
    server.server_close()
    cm.shutdown()
    assert got.get("/lumina/crossfader") == (0.5,)
    assert "/lumina/bpm" in got and "/lumina/layer/1/opacity" in got


def test_control_and_audio_settings_saved(tmp_path, qapp):
    from lumina.project.io import load_project, save_project
    s = Session()
    layer = s.layers.add_layer()
    s.control.set(osc_enabled=True, osc_in_port=9001, midi_inputs=["X"])
    s.control.add_mapping(ControlMapping(MIDI, "cc/1/9", f"layer:{layer.uid}:opacity", min=0.2, max=0.8))
    s.audio_settings.set(source="device", device="abc", gain=2.5, bass_max=180.0)
    s.ndi.add()
    path = tmp_path / "p.lumina"
    save_project(s, path)
    s2 = Session()
    load_project(s2, path)
    assert s2.control.osc_in_port == 9001 and s2.control.midi_inputs == ["X"]
    m = s2.control.mappings[0]
    assert (m.key, m.min, m.max) == ("cc/1/9", 0.2, 0.8)
    a = s2.audio_settings.settings
    assert (a.source, a.device, a.gain, a.bass_max) == ("device", "abc", 2.5, 180.0)
    assert len(s2.ndi.outputs) == 1
