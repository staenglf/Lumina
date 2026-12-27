"""PlaybackManager: opens one MediaSource per *live* clip and keeps it in sync with the models.

Live clips are
  * the active clip of every layer (+ the outgoing clip while a transition runs),
  * with the crossfader engaged: the clips of columns A and B of every layer,
  * the clip selected in the inspector (preview without audio), if not live anyway.

Two clips that use the same video file get independent decoders (independent
positions). Live inputs (camera, NDI) are captured once and shared by all
clips that use them (see lumina/inputs/live.py).
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer, Signal

from lumina.clips.clip import Clip
from lumina.layers.layer import Layer
from lumina.playback.audio_engine import AudioEngine
from lumina.playback.factory import create_source
from lumina.playback.source import MediaSource
from lumina.session import Session

log = logging.getLogger(__name__)


class PlaybackManager(QObject):
    source_error = Signal(str, str)   # layer uid, message
    source_changed = Signal(str)      # layer uid

    def __init__(self, session: Session, audio: AudioEngine | None = None, parent=None):
        super().__init__(parent)
        self.session = session
        self.audio = audio
        self._sources: dict[str, MediaSource] = {}       # clip uid -> source
        self._source_media: dict[str, str] = {}          # clip uid -> media id the source was opened for
        self._clips: dict[str, tuple[Layer, Clip]] = {}  # clip uid -> (layer, clip) for live clips
        self._preview: MediaSource | None = None
        self._preview_media: str | None = None
        self.preview_clip_uid: str | None = None         # selected, not live clip being previewed
        self._syncing = False
        self._pending = False
        session.layers.layer_added.connect(self._attach)
        session.layers.layer_removed.connect(lambda _: self.request_sync())
        session.layers.selection_changed.connect(self.request_sync)
        session.layers.column_launched.connect(self._on_column_launched)
        session.crossfader.changed.connect(self._on_crossfader)
        session.media.item_removed.connect(self._on_media_removed)
        session.media.options_changed.connect(self._on_media_options)
        session.media.action_requested.connect(self._on_media_action)
        for layer in session.layers:
            self._attach(layer)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()

    # --- queries ----------------------------------------------------------------
    def source_for(self, layer_id: str) -> MediaSource | None:
        """Source of the layer's active clip (Lumina 0.1 API)."""
        layer = self.session.layers.get(layer_id)
        clip = layer.active_clip if layer else None
        return self._sources.get(clip.uid) if clip else None

    def source_for_clip(self, clip_uid: str) -> MediaSource | None:
        return self._sources.get(clip_uid)

    def sources(self) -> dict[str, MediaSource]:
        return dict(self._sources)

    # --- model observation ---------------------------------------------------------
    def _attach(self, layer: Layer) -> None:
        layer.changed.connect(lambda prop, l=layer: self._on_layer_changed(l, prop))
        layer.live_changed.connect(self.request_sync)
        layer.clips_changed.connect(lambda l=layer: self._watch_clips(l))
        layer.clip_launched.connect(self._on_clip_launched)
        self._watch_clips(layer)
        self.request_sync()

    def _watch_clips(self, layer: Layer) -> None:
        for clip in layer.clips.values():
            if not clip.property("_pm_watched"):
                clip.setProperty("_pm_watched", True)
                clip.changed.connect(lambda prop, c=clip: self._on_clip_changed(c, prop))
        self.request_sync()

    def _on_layer_changed(self, layer: Layer, prop: str) -> None:
        if prop == "playing":
            for clip in layer.clips.values():
                src = self._sources.get(clip.uid)
                if src is not None:
                    src.play() if layer.playing else src.pause()
        elif prop in ("volume", "muted"):
            for clip in layer.clips.values():
                src = self._sources.get(clip.uid)
                if src is not None:
                    self._apply_volume(layer, clip, src)

    def _on_clip_changed(self, clip: Clip, prop: str) -> None:
        src = self._sources.get(clip.uid)
        if prop == "media_id":
            self.request_sync()
        elif src is not None and prop == "loop":
            src.set_loop(clip.loop)
        elif src is not None and prop == "speed":
            src.set_speed(clip.speed)

    def _on_crossfader(self, prop: str) -> None:
        if prop in ("enabled", "column_a", "column_b"):
            self.request_sync()

    def _on_media_removed(self, media_id: str) -> None:
        if self._preview_media == media_id:
            self.set_preview_media(None)
        self.request_sync()

    def _live_capture(self, media_id: str):
        """Running shared capture of a live library item (None if no clip uses it)."""
        item = self.session.media.get(media_id)
        if item is None or not item.is_live:
            return None
        from lumina.inputs.live import HUB
        return HUB.capture(f"{item.kind}:{item.device}")

    def _on_media_options(self, media_id: str) -> None:
        cap = self._live_capture(media_id)
        if cap is not None and hasattr(cap, "configure"):
            cap.configure(self.session.media.get(media_id).options)

    def _on_media_action(self, media_id: str, action: str) -> None:
        cap = self._live_capture(media_id)
        handler = getattr(cap, action, None) if cap is not None and action in ("skip",) else None
        if handler is not None:
            handler()

    def _on_clip_launched(self, clip_uid: str) -> None:
        self.sync()
        entry = self._clips.get(clip_uid)
        src = self._sources.get(clip_uid)
        if entry is None or src is None:
            return
        layer, clip = entry
        if clip.retrigger:
            src.seek(0.0)
        if layer.playing:
            src.play()

    def _on_column_launched(self, column: int) -> None:
        """Start all clips of the column together (sources were opened while triggering)."""
        self.sync()
        started = []
        for layer in self.session.layers:
            clip = layer.clip_at(column)
            src = self._sources.get(clip.uid) if clip else None
            if src is not None and clip.retrigger:
                src.pause()
                src.seek(0.0)
                started.append((layer, src))
        for layer, src in started:     # back-to-back: identical start time
            if layer.playing:
                src.play()

    # --- syncing sources -----------------------------------------------------------
    def request_sync(self, *_) -> None:
        """Coalesce many model signals into one sync on the next event-loop pass."""
        if not self._pending:
            self._pending = True
            QTimer.singleShot(0, self.sync)

    def desired_clips(self) -> dict[str, tuple[Layer, Clip]]:
        result: dict[str, tuple[Layer, Clip]] = {}
        xf = self.session.crossfader
        for layer in self.session.layers:
            if xf.enabled:
                clips = [layer.clip_at(xf.column_a), layer.clip_at(xf.column_b)]
                clips += layer.live_clips()   # keep the launched clips warm for when the fader is released
            else:
                clips = layer.live_clips()
            for clip in clips:
                if clip is not None and clip.media_id:
                    result[clip.uid] = (layer, clip)
        sel = self.session.layers.selected_clip
        self.preview_clip_uid = None
        if sel is not None and sel.media_id and sel.uid not in result:
            layer = self.session.layers.current
            result[sel.uid] = (layer, sel)
            self.preview_clip_uid = sel.uid
        return result

    def sync(self) -> None:
        self._pending = False
        if self._syncing:
            return
        self._syncing = True
        try:
            desired = self.desired_clips()
            stale = [u for u in self._sources if u not in desired
                     or self._source_media.get(u) != desired[u][1].media_id]
            retired = [self._sources.pop(u) for u in stale]
            for uid in stale:
                self._source_media.pop(uid, None)
            self._clips = desired
            changed_layers = set()
            for uid, (layer, clip) in desired.items():
                if uid in self._sources:
                    continue
                src = self._open(layer, clip, preview=uid == self.preview_clip_uid)
                if src is not None:
                    self._sources[uid] = src
                    self._source_media[uid] = clip.media_id
                    changed_layers.add(layer.uid)
            # close the old sources only now: a shared live input (camera, folder player) used by the
            # outgoing and the incoming clip stays open instead of restarting on every column launch
            for src in retired:
                self._close(src)
            self._stop_orphaned_live_inputs()
            for luid in changed_layers:
                self.source_changed.emit(luid)
        finally:
            self._syncing = False

    def _stop_orphaned_live_inputs(self) -> None:
        """Unused live inputs linger a few seconds (see LiveHub); one whose library item is gone stops now."""
        from lumina.inputs.live import HUB
        idle = HUB.idle()
        if not idle:
            return
        known = {f"{i.kind}:{i.device}" for i in self.session.media if i.is_live}
        for key in idle:
            if key not in known:
                HUB.stop(key)

    def _open(self, layer: Layer, clip: Clip, preview: bool = False) -> MediaSource | None:
        item = self.session.media.get(clip.media_id)
        if item is None or not item.ok:
            return None
        try:
            src = create_source(item, loop=clip.loop, with_audio=not preview)
        except Exception as exc:  # noqa: BLE001
            log.warning("Cannot open %s: %s", item.path, exc)
            self.source_error.emit(layer.uid, str(exc))
            return None
        if clip.speed != 1.0:
            src.set_speed(clip.speed)
        self._apply_volume(layer, clip, src, preview)
        if layer.playing or preview:
            src.play()
        if self.audio and not preview:
            self.audio.add_source(src)
        return src

    def _apply_volume(self, layer: Layer, clip: Clip, src: MediaSource, preview: bool = False) -> None:
        src.set_volume(0.0 if (layer.muted or preview) else layer.volume)

    def _close(self, src: MediaSource | None) -> None:
        if src is None:
            return
        if self.audio:
            self.audio.remove_source(src)
        src.close()

    def _poll(self) -> None:
        # reflect sources that stopped by themselves (non-looping end) in the model
        for uid, src in list(self._sources.items()):
            entry = self._clips.get(uid)
            if entry is None:
                continue
            layer, clip = entry
            if layer.active_clip is clip and layer.playing and src.finished:
                layer.set("playing", False)

    # --- transport ---------------------------------------------------------
    def seek(self, layer_id: str, seconds: float) -> None:
        src = self.source_for(layer_id)
        if src:
            src.seek(seconds)

    def restart(self, layer_id: str) -> None:
        self.seek(layer_id, 0.0)

    def restart_all(self) -> None:
        for src in self._sources.values():
            src.pause()
            src.seek(0.0)
        for uid, src in self._sources.items():
            entry = self._clips.get(uid)
            if entry is None or entry[0].playing:
                src.play()

    def set_all_playing(self, playing: bool) -> None:
        for layer in self.session.layers:
            layer.set("playing", playing)

    # --- preview of library media -------------------------------------------
    @property
    def preview_source(self) -> MediaSource | None:
        return self._preview

    @property
    def preview_media_id(self) -> str | None:
        return self._preview_media

    def set_preview_media(self, media_id: str | None) -> None:
        if media_id == self._preview_media:
            return
        self._close(self._preview)
        self._preview, self._preview_media = None, media_id
        item = self.session.media.get(media_id)
        if item is not None and item.ok:
            try:
                self._preview = create_source(item, loop=True, with_audio=False)
                self._preview.play()
            except Exception as exc:  # noqa: BLE001
                log.warning("Preview failed for %s: %s", item.path, exc)

    def shutdown(self) -> None:
        self._poll_timer.stop()
        self._close(self._preview)
        self._preview = None
        for uid in list(self._sources):
            self._close(self._sources.pop(uid))
