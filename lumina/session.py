"""Session: the complete document state of one Lumina project.

The session aggregates all models. Engines (playback, rendering, output) and
the UI observe these models; nothing in here depends on the GPU or widgets.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal

from lumina.core.performance import DEFAULT_COMPOSITION_SIZE
from lumina.effects.chain import EffectChain
from lumina.effects.presets import PresetLibrary
from lumina.layers.stack import LayerStack
from lumina.mapping.model import MappingModel
from lumina.media.library import MediaLibrary
from lumina.mixing.crossfader import Crossfader
from lumina.modulation.model import ModulationModel
from lumina.ndi.sender import NdiOutputs
from lumina.audio.analyzer import AudioSettingsModel
from lumina.control.manager import ControlModel
from lumina.capture.recorder import RecordSettingsModel
from lumina.output.config import OutputConfig
from lumina.sync.clock import BeatClock


class Session(QObject):
    modified_changed = Signal(bool)
    path_changed = Signal(str)
    composition_changed = Signal()
    content_changed = Signal()          # any change of the show (autosave), also after it was saved

    def __init__(self, preset_dir: Path | None = None, parent=None):
        super().__init__(parent)
        self.media = MediaLibrary(self)
        self.layers = LayerStack(self)
        self.mapping = MappingModel(self)
        self.output = OutputConfig(self)
        self.presets = PresetLibrary(preset_dir, self)
        self.master_fx = EffectChain("Composition", self)   # effects on the finished mix
        self.crossfader = Crossfader(self)
        self.clock = BeatClock(parent=self)
        self.modulation = ModulationModel(self)
        self.ndi = NdiOutputs(self)
        self.audio_settings = AudioSettingsModel(self)
        self.control = ControlModel(self)
        self.recording = RecordSettingsModel(self)
        self.strobe_limit_hz = 3.0     # photosensitivity safety: max flashes per second for Strobe
        self.flash_guard = True        # limit brightness flashes of the whole picture to strobe_limit_hz
        self.composition_size: tuple[int, int] = DEFAULT_COMPOSITION_SIZE
        self.path: str | None = None
        self._modified = False
        self._loading = False

        self.media.item_added.connect(self._dirty)
        self.media.options_changed.connect(self._dirty)
        self.media.item_removed.connect(self._on_media_removed)
        self.layers.layer_added.connect(self._on_layer_added)
        self.layers.layer_removed.connect(self._on_layer_removed)
        self.layers.order_changed.connect(self._dirty)
        self.mapping.surfaces_changed.connect(self._dirty)
        self.mapping.surface_changed.connect(self._dirty)
        self.mapping.settings_changed.connect(self._dirty)
        self.output.changed.connect(self._dirty)
        self.layers.columns_changed.connect(self._dirty)
        self.layers.settings_changed.connect(self._dirty)
        self.crossfader.changed.connect(self._dirty)
        self.clock.changed.connect(self._dirty)
        self.modulation.changed.connect(self._dirty)
        self.ndi.changed.connect(self._dirty)
        self.audio_settings.changed.connect(self._dirty)
        self.control.changed.connect(self._dirty)
        self.control.mappings_changed.connect(self._dirty)
        self.recording.changed.connect(self._dirty)
        self.master_fx.effects_changed.connect(self._dirty)
        self.master_fx.effect_value_changed.connect(self._dirty)
        self._watched_clips: set[str] = set()

    # --- dirty tracking ----------------------------------------------------
    @property
    def modified(self) -> bool:
        return self._modified

    def _dirty(self, *_):
        if not self._loading:
            self.set_modified(True)
            self.content_changed.emit()

    def set_modified(self, value: bool) -> None:
        if value != self._modified:
            self._modified = value
            self.modified_changed.emit(value)

    def set_path(self, path: str | None) -> None:
        self.path = path
        self.path_changed.emit(path or "")

    # --- cross-model consistency ---------------------------------------------
    def _on_layer_added(self, layer) -> None:
        layer.changed.connect(self._dirty)
        layer.clips_changed.connect(lambda l=layer: self._watch_clips(l))
        self._watch_clips(layer)
        self._dirty()

    def _watch_clips(self, layer) -> None:
        for clip in layer.clips.values():
            if clip.uid not in self._watched_clips:
                self._watched_clips.add(clip.uid)
                clip.changed.connect(self._dirty)
                clip.effects_changed.connect(self._dirty)
                clip.mix_fx.effects_changed.connect(self._dirty)
                clip.mix_fx.effect_value_changed.connect(self._dirty)
                clip.effect_value_changed.connect(self._dirty)
                clip.destroyed.connect(lambda *_, u=clip.uid: self._watched_clips.discard(u))
        self._dirty()

    def _on_layer_removed(self, uid: str) -> None:
        self.mapping.detach_layer(uid)
        self._dirty()

    def _on_media_removed(self, uid: str) -> None:
        # clips playing a removed medium are removed from the grid
        for layer in self.layers:
            for col, clip in list(layer.clips.items()):
                if clip.media_id == uid:
                    layer.remove_clip(col)
        self._dirty()

    def set_composition_size(self, w: int, h: int) -> None:
        size = (max(16, int(w)), max(16, int(h)))
        if size != self.composition_size:
            self.composition_size = size
            self.composition_changed.emit()
            self._dirty()

    # --- lifecycle ---------------------------------------------------------
    def clear(self) -> None:
        self._loading = True
        try:
            self.layers.clear()
            self.mapping.clear()
            self.media.clear()
            self.crossfader.load_dict({"enabled": False, "column_a": 0, "column_b": 1, "position": 0.0,
                                       "curve": "Linear"})
            self.clock.load_dict({})
            self.modulation.clear()
            self.ndi.load_list([])
            self.audio_settings.load_dict({})
            self.control.clear()
            self.recording.load_dict({})
            self.master_fx.clear()
            self.strobe_limit_hz = 3.0
            self.flash_guard = True
            self.composition_size = DEFAULT_COMPOSITION_SIZE
            self.composition_changed.emit()
            self.set_path(None)
        finally:
            self._loading = False
        self.set_modified(False)

    def begin_load(self) -> None:
        self._loading = True

    def end_load(self) -> None:
        self._loading = False
        self.set_modified(False)
