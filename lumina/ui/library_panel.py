"""Media Library panel: thumbnail grid with still previews (one frame per video; live inputs as a label)."""

from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import (QAbstractListModel, QMimeData, QModelIndex, QRect, QSize, QSortFilterProxyModel, Qt,
                            Signal)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QLineEdit, QListView, QMenu, QSlider,
                               QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from lumina.media.item import CAMERA, FOLDER, GOPRO, NDI
from lumina.media.library import MediaLibrary
from lumina.media.probe import file_dialog_filter
from lumina.media.thumbnails import ThumbnailService
from lumina.ui import theme
from lumina.ui.widgets import Toolbar, tool_button

MEDIA_MIME = "application/x-lumina-media"
UID_ROLE = Qt.ItemDataRole.UserRole + 1


def live_label(item) -> str:
    """Placeholder text for live inputs (no picture: a live preview would cost a decode per frame)."""
    return {CAMERA: "Cam", NDI: "NDI", GOPRO: "GoPro", FOLDER: "Folder"}.get(item.kind, "Live")


def live_status(item, short: bool = False) -> str:
    """Status of a camera / GoPro / folder player (empty for NDI); "not in use" while no clip plays it."""
    if item.kind not in (CAMERA, GOPRO, FOLDER):
        return ""
    from lumina.inputs.live import HUB
    cap = HUB.capture(f"{item.kind}:{item.device}")
    if cap is None or not hasattr(cap, "status_text"):
        return "not in use"
    return cap.status_short() if short else cap.status_text()


def media_ids_from_mime(mime: QMimeData) -> list[str]:
    if mime.hasFormat(MEDIA_MIME):
        return [u for u in bytes(mime.data(MEDIA_MIME)).decode().split("\n") if u]
    return []


def choose_folder_player(library: MediaLibrary, parent=None):
    """Ask for a folder and add a folder player for it (or return the existing one). None if cancelled."""
    folder = QFileDialog.getExistingDirectory(parent, "Folder Player: choose a folder with videos")
    if not folder:
        return None
    folder = os.path.normpath(folder)
    return library.add_live(FOLDER, folder, os.path.basename(folder) or folder)


def fill_live_input_menu(menu: QMenu, library: MediaLibrary, on_chosen=None) -> None:
    """Cameras / capture devices, folder player and NDI sources. Choosing one adds it to the library."""
    from lumina.inputs.camera import list_cameras
    from lumina.ndi.lib import DOWNLOAD_URL, NDILib
    from lumina.ndi.receiver import NDIFinder

    def add(kind, device, name):
        item = library.add_live(kind, device, name)
        if on_chosen:
            on_chosen(item)

    from lumina.inputs.gopro import DEFAULT_DEVICE, DISPLAY_NAME

    head = menu.addAction("Cameras & capture devices")
    head.setEnabled(False)
    cams = list_cameras()
    for cam in cams:
        w, h = cam.best_size()
        menu.addAction(f"   {cam.name}  ({w}×{h})", lambda c=cam: add(CAMERA, c.device, c.name))
    if not cams:
        a = menu.addAction("   no video capture device found")
        a.setEnabled(False)
    gp = menu.addAction(f"   {DISPLAY_NAME}", lambda: add(GOPRO, DEFAULT_DEVICE, DISPLAY_NAME))
    gp.setToolTip("GoPro HERO9+ over its own WLAN (connect this PC to the camera's WLAN first). "
                  "The stream starts when a clip uses it.")
    menu.addSeparator()
    head = menu.addAction("Video folder")
    head.setEnabled(False)

    def add_folder():
        item = choose_folder_player(library, menu.parentWidget())
        if item is not None and on_chosen:
            on_chosen(item)

    fp = menu.addAction("   Folder Player…", add_folder)
    fp.setToolTip("Plays all videos of a folder (incl. subfolders) in random order, endlessly, "
                  "with cross-fades. Settings in the inspector.")
    menu.addSeparator()
    head = menu.addAction("NDI® sources")
    head.setEnabled(False)
    finder = NDIFinder.instance()
    if not finder.start():
        a = menu.addAction(f"   {NDILib.status()} — get it at {DOWNLOAD_URL}")
        a.setEnabled(False)
        return
    names = finder.sources()
    for name in names:
        menu.addAction(f"   {name}", lambda n=name: add(NDI, n, n))
    if not names:
        a = menu.addAction("   searching… (reopen this menu in a moment)")
        a.setEnabled(False)


class MediaListModel(QAbstractListModel):
    def __init__(self, library: MediaLibrary, parent=None):
        super().__init__(parent)
        self.library = library
        self._ids: list[str] = library.ids()
        library.item_added.connect(self._on_added)
        library.item_removed.connect(self._on_removed)
        library.cleared.connect(self._reset)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._ids)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        uid = self._ids[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            item = self.library.get(uid)
            return item.name if item else ""
        if role == UID_ROLE:
            return uid
        if role == Qt.ItemDataRole.ToolTipRole:
            item = self.library.get(uid)
            if item:
                extra = f"\n⚠ {item.error}" if item.error else ""
                status = live_status(item)
                if status:
                    extra += f"\nStatus: {status}"
                return f"{item.name}\n{item.describe()}\n{item.path}{extra}"
        return None

    def flags(self, index):
        f = super().flags(index)
        return f | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else f

    def mimeTypes(self):
        return [MEDIA_MIME]

    def mimeData(self, indexes):
        mime = QMimeData()
        mime.setData(MEDIA_MIME, "\n".join(self._ids[i.row()] for i in indexes if i.isValid()).encode())
        return mime

    def index_of(self, uid: str) -> QModelIndex:
        return self.index(self._ids.index(uid)) if uid in self._ids else QModelIndex()

    def refresh(self, uid: str) -> None:
        idx = self.index_of(uid)
        if idx.isValid():
            self.dataChanged.emit(idx, idx)

    def _on_added(self, uid):
        self.beginInsertRows(QModelIndex(), len(self._ids), len(self._ids))
        self._ids.append(uid)
        self.endInsertRows()

    def _on_removed(self, uid):
        if uid in self._ids:
            row = self._ids.index(uid)
            self.beginRemoveRows(QModelIndex(), row, row)
            self._ids.pop(row)
            self.endRemoveRows()

    def _reset(self):
        self.beginResetModel()
        self._ids = self.library.ids()
        self.endResetModel()


class MediaDelegate(QStyledItemDelegate):
    def __init__(self, panel: "LibraryPanel"):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, option, index):
        w = self.panel.thumb_width
        return QSize(w + 8, int(w * 9 / 16) + 26)

    def paint(self, p: QPainter, option, index):
        uid = index.data(UID_ROLE)
        item = self.panel.library.get(uid)
        if item is None:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(3, 3, -3, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.setPen(QPen(QColor(theme.ACCENT if selected else (theme.BG4 if hovered else theme.BORDER)),
                      1.5 if selected else 1))
        p.setBrush(QColor(theme.BG2))
        p.drawRoundedRect(r, 3, 3)

        thumb_rect = QRect(r.x() + 1, r.y() + 1, r.width() - 2, int((r.width() - 2) * 9 / 16))
        p.fillRect(thumb_rect, QColor("#0a0a0b"))
        frames = [] if item.is_live else self.panel.thumbnails.frames(uid)
        if item.is_live:
            f = QFont(p.font()); f.setPointSizeF(15); f.setBold(True); p.setFont(f)
            p.setPen(QColor({CAMERA: "#6ee06e", NDI: "#9b6dff", GOPRO: "#4fc3f7", FOLDER: "#f0b35a"}
                            .get(item.kind, theme.TEXT_DIM)))
            p.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, live_label(item))
            status = live_status(item, short=True)
            if status:
                f2 = QFont(p.font()); f2.setPointSizeF(7); f2.setBold(False); p.setFont(f2)
                color = "#6ee06e" if status.startswith("live") else (theme.DANGER if status.startswith("signal")
                                                                      else theme.WARN)
                p.setPen(QColor(color if not status.startswith("not") else theme.TEXT_FAINT))
                sr = thumb_rect.adjusted(4, 0, -4, -3)
                p.drawText(sr, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
                           p.fontMetrics().elidedText(status, Qt.TextElideMode.ElideRight, sr.width()))
        elif frames:
            img = frames[0]
            s = img.size().scaled(thumb_rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(0, 0, s.width(), s.height())
            target.moveCenter(thumb_rect.center())
            p.drawImage(target, img)
        else:
            p.setPen(QColor(theme.TEXT_FAINT))
            p.drawText(thumb_rect, Qt.AlignmentFlag.AlignCenter, "…" if item.ok else "missing")

        # badges
        f = QFont(p.font()); f.setPointSizeF(7); f.setBold(True); p.setFont(f)
        badge = None if item.is_live else ("VID" if item.is_video else ("ANIM" if item.animated else "IMG"))
        if badge:
            br = QRect(thumb_rect.x() + 4, thumb_rect.y() + 4, 30 if badge == "ANIM" else 24, 13)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(br, 2, 2)
            p.setPen(QColor(theme.ACCENT if item.is_video else theme.WARN))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)
        if item.is_video and item.duration:
            m, s = divmod(int(round(item.duration)), 60)
            txt = f"{m}:{s:02d}"
            dr = QRect(thumb_rect.right() - 34, thumb_rect.bottom() - 16, 31, 13)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(dr, 2, 2)
            p.setPen(QColor(theme.TEXT))
            p.drawText(dr, Qt.AlignmentFlag.AlignCenter, txt)
        if not item.ok:
            p.fillRect(thumb_rect, QColor(229, 72, 77, 60))

        f.setBold(False); f.setPointSizeF(8); p.setFont(f)
        name_rect = QRect(r.x() + 5, thumb_rect.bottom() + 3, r.width() - 10, r.bottom() - thumb_rect.bottom() - 4)
        p.setPen(QColor(theme.TEXT if item.ok else theme.DANGER))
        name = p.fontMetrics().elidedText(item.name, Qt.TextElideMode.ElideMiddle, name_rect.width())
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        p.restore()


class MediaListView(QListView):
    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(2)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
            self.files_dropped.emit(paths)
            e.acceptProposedAction()
        else:
            e.ignore()


class LibraryPanel(QWidget):
    media_selected = Signal(str)          # single click
    media_activated = Signal(str)         # double click -> load into layer
    add_as_layer = Signal(list)           # media ids
    assign_to_surface = Signal(str)

    def __init__(self, library: MediaLibrary, thumbnails: ThumbnailService, parent=None):
        super().__init__(parent)
        self.library = library
        self.thumbnails = thumbnails
        self.thumb_width = 132
        self.last_dir = ""

        tb = Toolbar()
        imp = tb.add(tool_button("import", "Import media files (Ctrl+I)"))
        imp.clicked.connect(self.import_dialog)
        live = tb.add(tool_button("output", "Add live input: camera, capture card, NDI source"))
        live.setPopupMode(live.ToolButtonPopupMode.InstantPopup)
        self.live_menu = QMenu(live)
        self.live_menu.aboutToShow.connect(lambda: (self.live_menu.clear(),
                                                    fill_live_input_menu(self.live_menu, self.library)))
        live.setMenu(self.live_menu)
        rem = tb.add(tool_button("trash", "Remove selected media from library"))
        rem.clicked.connect(self.remove_selected)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…")
        self.search.setClearButtonEnabled(True)
        tb.add(self.search, 1)
        size = QSlider(Qt.Orientation.Horizontal)
        size.setRange(80, 240)
        size.setValue(self.thumb_width)
        size.setFixedWidth(60)
        size.setToolTip("Thumbnail size")
        size.valueChanged.connect(self._set_thumb_width)
        tb.add(size)

        self.model = MediaListModel(library, self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)

        self.view = MediaListView()
        self.view.setModel(self.proxy)
        self.delegate = MediaDelegate(self)
        self.view.setItemDelegate(self.delegate)
        self.view.clicked.connect(lambda idx: self.media_selected.emit(idx.data(UID_ROLE)))
        self.view.doubleClicked.connect(lambda idx: self.media_activated.emit(idx.data(UID_ROLE)))
        self.view.files_dropped.connect(self.import_files)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.view.selectionModel().currentChanged.connect(
            lambda cur, _: cur.isValid() and self.media_selected.emit(cur.data(UID_ROLE)))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(tb)
        lay.addWidget(self.view, 1)

        library.item_added.connect(lambda uid: self.thumbnails.request(library.get(uid)))
        library.item_updated.connect(self.model.refresh)
        library.item_removed.connect(self.thumbnails.forget)
        thumbnails.thumbnails_ready.connect(self.model.refresh)
        from lumina.inputs.gopro import EVENTS as GOPRO_EVENTS
        GOPRO_EVENTS.changed.connect(self._on_live_status)    # queued: emitted on worker threads
        from lumina.inputs.folder import EVENTS as FOLDER_EVENTS
        FOLDER_EVENTS.changed.connect(self._on_live_status)
        from lumina.inputs.camera import EVENTS as CAMERA_EVENTS
        CAMERA_EVENTS.changed.connect(self._on_live_status)
        for item in library:
            thumbnails.request(item)


    def _on_live_status(self, key: str) -> None:
        kind, _, device = key.partition(":")
        item = self.library.find_live(kind, device)
        if item is not None:
            self.model.refresh(item.uid)

    def _set_thumb_width(self, w: int):
        self.thumb_width = w
        self.view.doItemsLayout()

    def selected_ids(self) -> list[str]:
        return [i.data(UID_ROLE) for i in self.view.selectionModel().selectedIndexes()]

    def import_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Import media", self.last_dir, file_dialog_filter())
        if paths:
            self.last_dir = os.path.dirname(paths[0])
            self.import_files(paths)

    def import_files(self, paths: list[str]):
        expanded = []
        for p in paths:
            if os.path.isdir(p):
                expanded += [os.path.join(p, f) for f in sorted(os.listdir(p))]
            else:
                expanded.append(p)
        items = self.library.import_files(expanded)
        if items:
            idx = self.proxy.mapFromSource(self.model.index_of(items[-1].uid))
            self.view.scrollTo(idx)
        return items

    def remove_selected(self):
        for uid in self.selected_ids():
            self.library.remove(uid)

    def _context_menu(self, pos):
        ids = self.selected_ids()
        if not ids:
            return
        menu = QMenu(self)
        menu.addAction("Add as new layer(s)", lambda: self.add_as_layer.emit(ids))
        menu.addAction("Add clip to selected layer && launch", lambda: self.media_activated.emit(ids[0]))
        menu.addAction("Assign to selected surface (new layer)", lambda: self.assign_to_surface.emit(ids[0]))
        menu.addSeparator()
        item = self.library.get(ids[0])
        if item and os.path.exists(item.path):
            menu.addAction("Show in Explorer", lambda: subprocess.Popen(["explorer", "/select,", item.path]))
        menu.addAction("Remove from library", self.remove_selected)
        menu.exec(self.view.viewport().mapToGlobal(pos))
