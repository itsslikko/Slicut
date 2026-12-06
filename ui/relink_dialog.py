# slicut/ui/relink_dialog.py
from pathlib import Path


def collect_missing_media(clips_data: list[dict], bin_items: list[dict] | None = None) -> list[str]:
    """Collects unique missing file paths referenced by timeline clips (including sub_clips) and Media Bin items."""
    missing: list[str] = []
    seen: set[str] = set()

    def _check(fp: str):
        if not fp:
            return
        if fp in seen:
            return
        if not Path(fp).exists():
            seen.add(fp)
            missing.append(fp)

    def _walk_clip(cd: dict):
        for key in ("filepath", "orig_filepath", "reversed_filepath"):
            _check(str(cd.get(key, "") or ""))
        for sc in (cd.get("sub_clips") or []):
            if isinstance(sc, dict):
                _walk_clip(sc)

    for cd in (clips_data or []):
        if isinstance(cd, dict):
            _walk_clip(cd)

    for item in (bin_items or []):
        if isinstance(item, dict):
            _check(str(item.get("path", "") or ""))

    return missing


def auto_match_missing_in_folder(missing_paths: list[str], search_dir: str) -> dict[str, str]:
    """Recursively searches search_dir and maps missing file paths to matching filenames found on disk."""
    root = Path(search_dir)
    if not root.exists() or not root.is_dir() or not missing_paths:
        return {}

    needed_by_name: dict[str, list[str]] = {}
    for mp in missing_paths:
        name = Path(mp).name.lower()
        if name:
            needed_by_name.setdefault(name, []).append(mp)

    matched: dict[str, str] = {}
    for cand in root.rglob("*"):
        if not cand.is_file():
            continue
        key = cand.name.lower()
        if key in needed_by_name:
            resolved = str(cand.resolve())
            for orig in needed_by_name.pop(key):
                matched[orig] = resolved
            if not needed_by_name:
                break
    return matched


def apply_relink_map(data: dict, relink_map: dict[str, str]) -> int:
    """Rewrites missing paths in-place across project clips and media_bin using relink_map.
    Returns total number of path fields updated."""
    if not relink_map:
        return 0
    count = 0

    def _rewrite_clip(cd: dict):
        nonlocal count
        for key in ("filepath", "orig_filepath", "reversed_filepath"):
            old = cd.get(key, "")
            if old and old in relink_map:
                cd[key] = relink_map[old]
                count += 1
        for sc in (cd.get("sub_clips") or []):
            if isinstance(sc, dict):
                _rewrite_clip(sc)

    for cd in (data.get("clips") or []):
        if isinstance(cd, dict):
            _rewrite_clip(cd)

    mb = data.get("media_bin")
    if isinstance(mb, dict):
        for item in (mb.get("items") or []):
            if isinstance(item, dict):
                old = item.get("path", "")
                if old and old in relink_map:
                    item["path"] = relink_map[old]
                    count += 1

    return count


try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
        QPushButton, QVBoxLayout,
    )

    class MissingMediaDialog(QDialog):
        """Interactive dialog to relink moved or renamed media files when opening a saved project."""

        def __init__(self, missing_paths: list[str], parent=None):
            super().__init__(parent)
            self.missing_paths = list(missing_paths)
            self.relink_map: dict[str, str] = {}
            self.setWindowTitle("SliCut — Relink Missing Media")
            self.resize(640, 400)
            self._build_ui()
            self._refresh_list()

        def _build_ui(self):
            lay = QVBoxLayout(self)
            lay.setSpacing(10)

            lbl = QLabel(
                f"{len(self.missing_paths)} media file(s) referenced by this project could not be found at their saved path.\n"
                "Choose a folder to auto-match moved files by name, or relink individual files."
            )
            lbl.setWordWrap(True)
            lay.addWidget(lbl)

            self.list_widget = QListWidget()
            lay.addWidget(self.list_widget, 1)

            self.lbl_status = QLabel("0 relinked.")
            self.lbl_status.setStyleSheet("color: #8A909E; font-size: 12px;")
            lay.addWidget(self.lbl_status)

            act_row = QHBoxLayout()
            self.btn_folder = QPushButton("Locate Folder (Auto-Match)...")
            self.btn_folder.setObjectName("PrimaryBtn")
            self.btn_folder.clicked.connect(self._locate_folder)

            self.btn_single = QPushButton("Relink Selected File...")
            self.btn_single.clicked.connect(self._relink_selected)

            act_row.addWidget(self.btn_folder)
            act_row.addWidget(self.btn_single)
            act_row.addStretch()
            lay.addLayout(act_row)

            foot = QHBoxLayout()
            foot.addStretch()
            self.btn_skip = QPushButton("Open Anyway")
            self.btn_skip.clicked.connect(self.reject)
            self.btn_apply = QPushButton("Apply Relinks & Open")
            self.btn_apply.setObjectName("PrimaryBtn")
            self.btn_apply.clicked.connect(self.accept)
            foot.addWidget(self.btn_skip)
            foot.addWidget(self.btn_apply)
            lay.addLayout(foot)

        def _refresh_list(self):
            self.list_widget.clear()
            for mp in self.missing_paths:
                if mp in self.relink_map:
                    txt = f"[RELINKED] {Path(mp).name}  ->  {self.relink_map[mp]}"
                else:
                    txt = f"[MISSING]  {Path(mp).name}  ({mp})"
                it = QListWidgetItem(txt)
                it.setData(Qt.UserRole, mp)
                self.list_widget.addItem(it)
            n_ok = len(self.relink_map)
            self.lbl_status.setText(f"{n_ok} of {len(self.missing_paths)} file(s) relinked.")
            self.btn_apply.setEnabled(n_ok > 0)

        def _locate_folder(self):
            folder = QFileDialog.getExistingDirectory(self, "Select Folder Containing Moved Media", str(Path.home()))
            if not folder:
                return
            remaining = [mp for mp in self.missing_paths if mp not in self.relink_map]
            found = auto_match_missing_in_folder(remaining, folder)
            self.relink_map.update(found)
            self._refresh_list()

        def _relink_selected(self):
            it = self.list_widget.currentItem()
            if not it:
                return
            orig = it.data(Qt.UserRole)
            if not orig:
                return
            picked, _ = QFileDialog.getOpenFileName(
                self,
                f"Locate Replacement for {Path(orig).name}",
                str(Path.home()),
                "Media Files (*.mp4 *.mkv *.mov *.webm *.avi *.wav *.mp3 *.flac *.ogg *.m4a *.png *.jpg *.jpeg *.webp *.bmp);;All Files (*)",
            )
            if picked and Path(picked).exists():
                self.relink_map[orig] = str(Path(picked).resolve())
                self._refresh_list()
except Exception:
    MissingMediaDialog = None
