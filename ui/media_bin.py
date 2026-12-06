# slicut/ui/media_bin.py
from pathlib import Path
from urllib.parse import unquote
from PySide6.QtCore import QByteArray, QEvent, QMimeData, QPoint, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDrag, QFont, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout,
    QWidget,
)
from icons import get_icon

SUPPORTED_MEDIA_EXTS = {
    ".mp4", ".mkv", ".mov", ".webm", ".avi",
    ".wav", ".mp3", ".flac", ".ogg", ".m4a",
    ".png", ".jpg", ".jpeg", ".webp", ".bmp",
}

SLICUT_MEDIA_MIME = "application/x-slicut-media"


def _raw_local_paths_from_mime(mime: QMimeData) -> list[str]:
    candidates = []
    if mime.hasUrls():
        for url in mime.urls():
            if url.isLocalFile():
                candidates.append(url.toLocalFile())
            else:
                s = url.toString()
                if s.startswith("file://"):
                    candidates.append(unquote(s[7:]))
    if not candidates and mime.hasFormat("text/uri-list"):
        raw = bytes(mime.data("text/uri-list")).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("file://"):
                candidates.append(unquote(line[7:]))
            elif line and Path(line).exists():
                candidates.append(line)
    if not candidates and mime.hasText():
        for line in mime.text().splitlines():
            line = line.strip()
            if line.startswith("file://"):
                candidates.append(unquote(line[7:]))
            elif line and Path(line).exists():
                candidates.append(line)
    return candidates


def extract_media_entries_from_mime(mime: QMimeData, base_folder: str = "") -> tuple[list[tuple[str, str]], list[str]]:
    """Extracts BOTH individual media files AND recursively scanned OS folders.
    Returns (list of (filepath, target_bin_folder), list of created_folders)."""
    raw_paths = _raw_local_paths_from_mime(mime)
    entries = []
    created_folders = []
    seen = set()

    for raw in raw_paths:
        p = Path(raw)
        if not p.exists():
            continue
        if p.is_dir():
            sub_root = f"{base_folder}/{p.name}" if base_folder else p.name
            created_folders.append(sub_root)
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                    fp = str(child)
                    if fp in seen:
                        continue
                    seen.add(fp)
                    rel_parent = child.parent.relative_to(p)
                    if str(rel_parent) in ("", "."):
                        fld = sub_root
                    else:
                        fld = f"{sub_root}/{rel_parent.as_posix()}"
                        created_folders.append(fld)
                    entries.append((fp, fld))
        elif p.is_file() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
            fp = str(p)
            if fp not in seen:
                seen.add(fp)
                entries.append((fp, base_folder))

    return entries, created_folders


def extract_media_paths_from_mime(mime: QMimeData) -> list[str]:
    entries, _ = extract_media_entries_from_mime(mime, "")
    return [fp for fp, _ in entries]


def _make_folder_icon(color: str = "#E5A00D") -> QIcon:
    pm = QPixmap(96, 72)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(QColor(color).darker(125)))
    p.drawRoundedRect(6, 10, 34, 16, 4, 4)
    p.setBrush(QBrush(QColor(color)))
    p.drawRoundedRect(6, 18, 84, 46, 6, 6)
    p.end()
    return QIcon(pm)


def _make_media_thumb_icon(meta: dict, thumb_img: QImage | None) -> QIcon:
    pm = QPixmap(96, 64)
    pm.fill(QColor("#1A1C22"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)

    if thumb_img and not thumb_img.isNull():
        scaled = thumb_img.scaled(96, 64, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        sx = max(0, (scaled.width() - 96) // 2)
        sy = max(0, (scaled.height() - 64) // 2)
        p.drawImage(0, 0, scaled, sx, sy, 96, 64)
    else:
        bg = QColor("#18302B") if meta.get("media_type") == "audio" else QColor("#252830")
        p.fillRect(0, 0, 96, 64, bg)
        p.setPen(QColor("#34D399") if meta.get("media_type") == "audio" else QColor("#8A909E"))
        p.setFont(QFont("Inter", 11, QFont.Bold))
        p.drawText(pm.rect(), Qt.AlignCenter, "AUDIO" if meta.get("media_type") == "audio" else "MEDIA")

    dur = float(meta.get("duration", 0.0))
    dur_txt = f"{int(dur // 60)}:{int(dur % 60):02d}" if dur >= 60 else f"{dur:.1f}s"
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(QColor(0, 0, 0, 195)))
    p.drawRoundedRect(54, 45, 38, 15, 3, 3)
    p.setPen(QColor("#FFFFFF"))
    p.setFont(QFont("Inter", 8, QFont.Bold))
    p.drawText(54, 45, 38, 15, Qt.AlignCenter, dur_txt)

    p.setPen(QPen(QColor("#333742"), 1))
    p.setBrush(Qt.NoBrush)
    p.drawRect(0, 0, 95, 63)
    p.end()
    return QIcon(pm)


class MediaBinListWidget(QListWidget):
    """QListWidget supporting:
    1. External OS file & folder drops (into current folder OR directly onto a bin folder icon)
    2. Internal drag of bin media items INTO a bin folder icon
    3. Dragging bin media items out onto the Timeline."""
    external_entries_dropped = Signal(list, list)  # entries[(fp, folder)], new_folders
    internal_move_to_folder = Signal(str, str)     # filepath, target_folder
    request_rename = Signal()
    request_delete = Signal()
    request_add_to_timeline = Signal(str)

    def __init__(self, get_cur_folder_fn, parent=None):
        super().__init__(parent)
        self._get_cur_folder = get_cur_folder_fn
        self.setObjectName("MediaBinList")
        self.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.viewport().installEventFilter(self)

        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setResizeMode(QListWidget.Adjust)
        self.setWrapping(True)
        self.setSpacing(6)
        self._drag_start_pos: QPoint | None = None
        self._set_grid_mode(True)

    def _set_grid_mode(self, grid: bool):
        if grid:
            self.setViewMode(QListWidget.IconMode)
            self.setIconSize(QSize(96, 64))
            self.setGridSize(QSize(110, 92))
            self.setWordWrap(True)
        else:
            self.setViewMode(QListWidget.ListMode)
            self.setIconSize(QSize(44, 30))
            self.setGridSize(QSize())
            self.setWordWrap(False)

    def _set_drag_highlight(self, active: bool):
        self.setProperty("dragActive", active)
        self.style().unpolish(self)
        self.style().polish(self)

    def _folder_at_pos(self, pos: QPoint) -> str | None:
        it = self.itemAt(pos)
        if it and it.data(Qt.UserRole) == "folder":
            return it.data(Qt.UserRole + 1)
        return None

    def eventFilter(self, obj, event):
        if obj is self.viewport():
            et = event.type()
            if et == QEvent.DragEnter:
                self.dragEnterEvent(event)
                return True
            if et == QEvent.DragMove:
                self.dragMoveEvent(event)
                return True
            if et == QEvent.DragLeave:
                self.dragLeaveEvent(event)
                return True
            if et == QEvent.Drop:
                self.dropEvent(event)
                return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(SLICUT_MEDIA_MIME):
            event.acceptProposedAction()
            return
        raw = _raw_local_paths_from_mime(event.mimeData())
        if raw:
            self._set_drag_highlight(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        if event.mimeData().hasFormat(SLICUT_MEDIA_MIME):
            fld = self._folder_at_pos(pos)
            if fld is not None:
                it = self.itemAt(pos)
                if it:
                    self.setCurrentItem(it)
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if _raw_local_paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._set_drag_highlight(False)

    def dropEvent(self, event):
        self._set_drag_highlight(False)
        pos = event.position().toPoint()
        target_folder = self._folder_at_pos(pos)

        # Case 1: Internal drag of a bin media file INTO a folder inside the bin
        if event.mimeData().hasFormat(SLICUT_MEDIA_MIME):
            if target_folder is not None:
                fp = bytes(event.mimeData().data(SLICUT_MEDIA_MIME)).decode("utf-8", errors="ignore")
                if fp:
                    self.internal_move_to_folder.emit(fp, target_folder)
                    event.acceptProposedAction()
                    return
            event.ignore()
            return

        # Case 2: External OS files or OS folders dropped into bin (or directly onto a bin folder)
        dest_folder = target_folder if target_folder is not None else self._get_cur_folder()
        entries, created_folders = extract_media_entries_from_mime(event.mimeData(), dest_folder)
        if entries or created_folders:
            self.external_entries_dropped.emit(entries, created_folders)
            event.acceptProposedAction()
            return
        event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_start_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not (event.buttons() & Qt.LeftButton) or self._drag_start_pos is None:
            super().mouseMoveEvent(event)
            return
        if (event.position().toPoint() - self._drag_start_pos).manhattanLength() < QApplication.startDragDistance():
            return
        item = self.currentItem()
        if not item or item.data(Qt.UserRole) != "media":
            return
        payload = item.data(Qt.UserRole + 1)
        if not payload:
            return
        self._drag_start_pos = None

        mime = QMimeData()
        mime.setData(SLICUT_MEDIA_MIME, QByteArray(str(payload).encode("utf-8")))
        mime.setUrls([QUrl.fromLocalFile(str(payload))])
        mime.setText(str(payload))

        drag = QDrag(self)
        drag.setMimeData(mime)
        pm = item.icon().pixmap(72, 48)
        if not pm.isNull():
            drag.setPixmap(pm)
            drag.setHotSpot(QPoint(pm.width() // 2, pm.height() // 2))
        drag.exec(Qt.CopyAction | Qt.MoveAction)

    def mouseReleaseEvent(self, event):
        self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F2:
            self.request_rename.emit()
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.request_delete.emit()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        if not item:
            return
        self.setCurrentItem(item)
        kind = item.data(Qt.UserRole)
        val = item.data(Qt.UserRole + 1)

        menu = QMenu(self)
        act_add = menu.addAction("Add to Timeline") if kind == "media" else None
        act_ren = menu.addAction("Rename (F2)")
        menu.addSeparator()
        act_del = menu.addAction("Delete")
        chosen = menu.exec(event.globalPos())
        if act_add and chosen == act_add and val:
            self.request_add_to_timeline.emit(val)
        elif chosen == act_ren:
            self.request_rename.emit()
        elif chosen == act_del:
            self.request_delete.emit()


class KdenliveMediaBin(QWidget):
    """Project Bin with folders, thumbnails, OS file & folder drop, internal drag-to-folder, and Bin->Timeline drag."""
    import_requested = Signal()
    entries_dropped = Signal(list)     # list of (filepath, target_folder)
    media_activated = Signal(str)
    media_double_clicked = Signal(str)
    placeholder_requested = Signal()
    url_download_requested = Signal()
    media_deleted = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_folder = ""
        self.folders: set[str] = set()
        self.items_meta: dict[str, dict] = {}
        self.items_thumb: dict[str, QImage | None] = {}
        self._grid_mode = True
        self.setAcceptDrops(True)
        self._build_ui()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(4)

        self.btn_add = QPushButton()
        self.btn_add.setObjectName("PrimaryBtn")
        self.btn_add.setFixedSize(28, 28)
        self.btn_add.setToolTip("Import Media Files")
        self.btn_add.clicked.connect(self.import_requested.emit)

        self.btn_up = QPushButton()
        self.btn_up.setFixedSize(28, 28)
        self.btn_up.setToolTip("Up to Parent Folder")
        self.btn_up.clicked.connect(self._go_up)

        self.btn_folder = QPushButton()
        self.btn_folder.setFixedSize(28, 28)
        self.btn_folder.setToolTip("Create New Bin Folder")
        self.btn_folder.clicked.connect(self._create_folder)

        self.btn_url_dl = QPushButton()
        self.btn_url_dl.setFixedSize(28, 28)
        self.btn_url_dl.setToolTip("Download Media from URL (yt-dlp / Direct)")
        self.btn_url_dl.clicked.connect(self.url_download_requested.emit)

        self.btn_placeholder = QPushButton()
        self.btn_placeholder.setFixedSize(28, 28)
        self.btn_placeholder.setToolTip("Add Empty Canvas / Placeholder Clip")
        self.btn_placeholder.clicked.connect(self.placeholder_requested.emit)

        self.btn_del = QPushButton()
        self.btn_del.setFixedSize(28, 28)
        self.btn_del.setToolTip("Remove Selected Item (Del)")
        self.btn_del.clicked.connect(self.delete_selected)

        self.btn_view = QPushButton()
        self.btn_view.setFixedSize(28, 28)
        self.btn_view.setToolTip("Toggle Grid / List View")
        self.btn_view.clicked.connect(self._toggle_view)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search bin...")
        self.search_edit.setFixedHeight(28)
        self.search_edit.textChanged.connect(self.refresh)

        for b in (self.btn_add, self.btn_url_dl, self.btn_up, self.btn_folder, self.btn_placeholder, self.btn_del, self.btn_view):
            bar.addWidget(b)
        bar.addWidget(self.search_edit, 1)
        lay.addLayout(bar)

        self.lbl_path = QLabel("Project Bin")
        self.lbl_path.setStyleSheet("color: #8A909E; font-size: 11px; font-weight: 600; padding-left: 2px;")
        lay.addWidget(self.lbl_path)

        self.list_widget = MediaBinListWidget(lambda: self.current_folder)
        self.list_widget.external_entries_dropped.connect(self._on_external_entries)
        self.list_widget.internal_move_to_folder.connect(self._on_internal_move)
        self.list_widget.itemDoubleClicked.connect(self._on_double_click)
        self.list_widget.request_rename.connect(self.rename_selected)
        self.list_widget.request_delete.connect(self.delete_selected)
        self.list_widget.request_add_to_timeline.connect(self.media_activated.emit)
        lay.addWidget(self.list_widget, 1)

    def _on_external_entries(self, entries: list, new_folders: list):
        for f in new_folders:
            self.folders.add(f)
        if entries:
            self.entries_dropped.emit(entries)
        self.refresh()

    def _on_internal_move(self, filepath: str, target_folder: str):
        if filepath in self.items_meta:
            self.items_meta[filepath]["folder"] = target_folder
            self.refresh()

    def dragEnterEvent(self, event):
        if _raw_local_paths_from_mime(event.mimeData()):
            self.list_widget._set_drag_highlight(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.list_widget._set_drag_highlight(False)

    def dropEvent(self, event):
        self.list_widget._set_drag_highlight(False)
        entries, created_folders = extract_media_entries_from_mime(event.mimeData(), self.current_folder)
        if entries or created_folders:
            self._on_external_entries(entries, created_folders)
            event.acceptProposedAction()

    def apply_icons(self, ic_color: str):
        self.btn_add.setIcon(get_icon("plus", "#FFFFFF", 15))
        self.btn_up.setIcon(get_icon("up_folder", ic_color, 15))
        self.btn_folder.setIcon(get_icon("folder_add", ic_color, 15))
        self.btn_url_dl.setIcon(get_icon("download", ic_color, 15))
        self.btn_placeholder.setIcon(get_icon("canvas", ic_color, 15))
        self.btn_del.setIcon(get_icon("trash", ic_color, 15))
        self.btn_view.setIcon(get_icon("list" if self._grid_mode else "grid", ic_color, 15))

    def _toggle_view(self):
        self._grid_mode = not self._grid_mode
        self.list_widget._set_grid_mode(self._grid_mode)
        self.btn_view.setIcon(get_icon("list" if self._grid_mode else "grid", "#ECEEF2", 15))

    def _go_up(self):
        if not self.current_folder:
            return
        self.current_folder = self.current_folder.rsplit("/", 1)[0] if "/" in self.current_folder else ""
        self.refresh()

    def _create_folder(self):
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        if ok and name.strip():
            clean = name.strip().replace("/", "_")
            full = f"{self.current_folder}/{clean}" if self.current_folder else clean
            self.folders.add(full)
            self.refresh()

    def rename_selected(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        kind = item.data(Qt.UserRole)
        val = item.data(Qt.UserRole + 1)
        if kind == "media" and val in self.items_meta:
            cur_name = self.items_meta[val]["name"]
            new_name, ok = QInputDialog.getText(self, "Rename Media", "Display name:", text=cur_name)
            if ok and new_name.strip():
                self.items_meta[val]["name"] = new_name.strip()
                self.refresh()
        elif kind == "folder" and val in self.folders:
            base = val.rsplit("/", 1)[-1]
            parent = val.rsplit("/", 1)[0] if "/" in val else ""
            new_base, ok = QInputDialog.getText(self, "Rename Folder", "Folder name:", text=base)
            if ok and new_base.strip():
                clean = new_base.strip().replace("/", "_")
                new_full = f"{parent}/{clean}" if parent else clean
                updated_folders = set()
                for f in self.folders:
                    if f == val:
                        updated_folders.add(new_full)
                    elif f.startswith(val + "/"):
                        updated_folders.add(new_full + f[len(val):])
                    else:
                        updated_folders.add(f)
                self.folders = updated_folders
                for meta in self.items_meta.values():
                    mf = meta.get("folder", "")
                    if mf == val:
                        meta["folder"] = new_full
                    elif mf.startswith(val + "/"):
                        meta["folder"] = new_full + mf[len(val):]
                self.refresh()

    def delete_selected(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        kind = item.data(Qt.UserRole)
        val = item.data(Qt.UserRole + 1)
        if kind == "folder" and val in self.folders:
            parent = val.rsplit("/", 1)[0] if "/" in val else ""
            for meta in self.items_meta.values():
                mf = meta.get("folder", "")
                if mf == val or mf.startswith(val + "/"):
                    meta["folder"] = parent
            self.folders = {f for f in self.folders if f != val and not f.startswith(val + "/")}
        elif kind == "media" and val in self.items_meta:
            self.items_meta.pop(val, None)
            self.items_thumb.pop(val, None)
            self.media_deleted.emit(val)
        self.refresh()

    def add_media_item(self, meta: dict, thumb_img: QImage | None):
        fp = meta["path"]
        self.items_meta[fp] = meta
        self.items_thumb[fp] = thumb_img
        if meta.get("folder"):
            self.folders.add(meta["folder"])
        self.refresh()

    def _on_double_click(self, item: QListWidgetItem):
        kind = item.data(Qt.UserRole)
        val = item.data(Qt.UserRole + 1)
        if kind == "folder":
            self.current_folder = val
            self.refresh()
        elif kind == "media" and val:
            self.media_double_clicked.emit(val)

    def refresh(self):
        self.list_widget.clear()
        self.lbl_path.setText(f"Project Bin / {self.current_folder}" if self.current_folder else "Project Bin")
        q = self.search_edit.text().strip().lower()

        folder_icon = _make_folder_icon("#E5A00D")
        prefix = f"{self.current_folder}/" if self.current_folder else ""
        shown_subs = set()
        for f in sorted(self.folders):
            if self.current_folder and not f.startswith(prefix):
                continue
            rem = f[len(prefix):] if prefix else f
            sub = rem.split("/", 1)[0]
            full_sub = f"{prefix}{sub}" if prefix else sub
            if sub and full_sub not in shown_subs and (not q or q in sub.lower()):
                shown_subs.add(full_sub)
                it = QListWidgetItem(folder_icon, sub)
                it.setToolTip(f"Folder: {sub}\nDouble-click to open • Drag media here to move inside")
                it.setData(Qt.UserRole, "folder")
                it.setData(Qt.UserRole + 1, full_sub)
                self.list_widget.addItem(it)

        for fp, meta in self.items_meta.items():
            item_folder = meta.get("folder", "")
            if not q and item_folder != self.current_folder:
                continue
            if q and q not in meta["name"].lower():
                continue
            icon = _make_media_thumb_icon(meta, self.items_thumb.get(fp))
            short_name = meta["name"] if len(meta["name"]) <= 16 else meta["name"][:13] + "..."
            it = QListWidgetItem(icon, short_name)
            tip = f"{meta['name']} ({meta['duration']:.1f}s)"
            if meta.get("is_vfr"):
                tip += f"\n[VFR Warning: avg {meta.get('avg_fps', 0)} vs {meta.get('r_fps', 0)} fps]"
            it.setToolTip(tip)
            it.setData(Qt.UserRole, "media")
            it.setData(Qt.UserRole + 1, fp)
            self.list_widget.addItem(it)
