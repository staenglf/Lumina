"""MIDI input via python-rtmidi (Windows MM / CoreMIDI / ALSA). Messages are
converted to (key, value) and posted to the ControlManager from rtmidi's thread."""

from __future__ import annotations

import logging

from lumina.control.manager import MIDI, midi_key

log = logging.getLogger(__name__)


def available_ports() -> list[str]:
    try:
        import rtmidi
        probe = rtmidi.MidiIn()
        try:
            return list(probe.get_ports())
        finally:
            probe.delete()
    except Exception as exc:  # noqa: BLE001
        log.warning("MIDI unavailable: %s", exc)
        return []


class MidiInput:
    def __init__(self, post):
        self.post = post
        self._ins: list = []
        self.opened: list[str] = []
        self.error = ""

    def open(self, names: list[str] | None) -> None:
        """Open the named ports ([] = all ports, None = MIDI off)."""
        self.close()
        if names is None:
            return
        try:
            import rtmidi
        except ImportError as exc:
            self.error = f"python-rtmidi missing: {exc}"
            return
        self.error = ""
        for index, name in enumerate(available_ports()):
            if names and name not in names:
                continue
            try:
                mi = rtmidi.MidiIn()
                mi.ignore_types(sysex=True, timing=True, active_sense=True)
                mi.set_callback(self._callback)
                mi.open_port(index)
                self._ins.append(mi)
                self.opened.append(name)
                log.info("MIDI input opened: %s", name)
            except Exception as exc:  # noqa: BLE001  (port busy, unplugged, ...)
                self.error = f"{name}: {exc}"
                log.warning("Could not open MIDI input %s: %s", name, exc)

    def _callback(self, event, _data=None) -> None:
        msg, _delta = event
        r = midi_key(msg)
        if r is not None:
            self.post(MIDI, r[0], r[1])

    def close(self) -> None:
        for mi in self._ins:
            try:
                mi.cancel_callback()
                mi.close_port()
                mi.delete()
            except Exception:  # noqa: BLE001
                pass
        self._ins, self.opened = [], []
