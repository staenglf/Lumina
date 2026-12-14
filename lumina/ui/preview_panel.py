"""Preview panel: the medium selected in the library, the selected clip or the selected layer."""

from __future__ import annotations

from PySide6.QtWidgets import QButtonGroup, QLabel, QPushButton, QVBoxLayout, QWidget

from lumina.render.views import TextureView
from lumina.ui.widgets import Toolbar

MEDIA, CLIP, LAYER = "media", "clip", "layer"


class PreviewPanel(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services
        self.session = services.session
        self.mode = CLIP
        self.follow = CLIP            # what selection changes show: the clip or the whole layer
        self.view = TextureView(services.engine)
        self.view.placeholder = "Select a medium, clip or layer"
        self.title = QLabel("Preview")
        self.title.setObjectName("title")
        self.info = QLabel("")
        self.info.setObjectName("dim")
        self.btn_clip = QPushButton("Clip")
        self.btn_clip.setToolTip("Show the selected clip with its effects (before transform and mixing). "
                                 "Clips that are not launched are previewed without audio.")
        self.btn_layer = QPushButton("Layer")
        self.btn_layer.setToolTip("Show the selected layer as it is mixed (transform, transition, opacity)")
        group = QButtonGroup(self)
        for b in (self.btn_clip, self.btn_layer):
            b.setCheckable(True)
            b.setFixedWidth(48)
            group.addButton(b)
        self.btn_clip.setChecked(True)
        self.btn_clip.clicked.connect(lambda: self._set_follow(CLIP))
        self.btn_layer.clicked.connect(lambda: self._set_follow(LAYER))
        tb = Toolbar()
        tb.add(self.title)
        tb.add_stretch()
        tb.add(self.info)
        tb.add(self.btn_clip)
        tb.add(self.btn_layer)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.view, 1)
        deck = self.session.layers
        deck.selection_changed.connect(self.show_selection)
        deck.current_changed.connect(lambda _: self.show_selection())
        deck.grid_changed.connect(self._refresh_text)
        self.show_selection()

    def _set_follow(self, mode: str) -> None:
        self.follow = mode
        self.show_selection()

    def show_media(self, media_id: str) -> None:
        item = self.session.media.get(media_id)
        if item is None:
            return
        self.mode = MEDIA
        self.services.playback.set_preview_media(media_id)
        self.view.set_provider(self.services.engine.preview_texture)
        self.title.setText(item.name)
        self.info.setText(item.describe() if item.ok else (item.error or "missing"))

    def show_selection(self) -> None:
        if self.follow == CLIP and self.session.layers.selected_clip is not None:
            self.show_clip()
        else:
            self.show_layer()

    def show_clip(self) -> None:
        clip = self.session.layers.selected_clip
        if clip is None:
            return self.show_layer()
        self.mode = CLIP
        self.services.playback.set_preview_media(None)
        uid = clip.uid
        self.view.set_provider(lambda: self.services.engine.clip_texture(uid))
        self._refresh_text()

    def show_layer(self) -> None:
        layer = self.session.layers.current
        self.mode = LAYER
        self.services.playback.set_preview_media(None)
        if layer is None:
            self.view.set_provider(None)
            self.title.setText("Preview")
            self.info.setText("")
            return
        uid = layer.uid
        self.view.set_provider(lambda: self.services.engine.layer_texture(uid))
        self._refresh_text()

    def _refresh_text(self) -> None:
        deck = self.session.layers
        if self.mode == CLIP and deck.selected_clip is not None:
            clip = deck.selected_clip
            layer = deck.current
            live = layer is not None and clip in layer.live_clips()
            self.title.setText(clip.display_name(self.session.media))
            self.info.setText("Clip · live" if live else "Clip · preview")
        elif self.mode == LAYER and deck.current is not None:
            layer = deck.current
            item = self.session.media.get(layer.media_id)
            self.title.setText(layer.name)
            self.info.setText(f"Layer · {item.name}" if item else "Layer · empty")
