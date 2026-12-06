# slicut/ui/community_kits.py
"""Community Kits Browser & Direct .slicutpack URL Installer with SHA-256 verification."""
import hashlib
import json
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from config import CONFIG
from kit_manager import compare_versions


def validate_kit_download_url(url: str) -> tuple[bool, str]:
    """Validates that a kit or catalog URL uses http:// or https:// with a valid host."""
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False, "Only http:// and https:// URLs are allowed."
    if not parsed.netloc:
        return False, "URL is missing a host name."
    return True, ""


def validate_catalog_data(data) -> list[dict]:
    """Validates and normalizes a Community Kits catalog.json payload.
    Accepts either {'kits': [...]} or a top-level JSON list of kit dicts."""
    if isinstance(data, dict):
        raw_list = data.get("kits")
        if not isinstance(raw_list, list):
            raise ValueError("Catalog JSON must contain a 'kits' list.")
    elif isinstance(data, list):
        raw_list = data
    else:
        raise ValueError("Catalog JSON must be an object with a 'kits' list.")

    cleaned: list[dict] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        url = str(item.get("download_url", "") or "").strip()
        ok_u, _ = validate_kit_download_url(url)
        if not ok_u:
            continue
        kid = str(item.get("id", "") or "").strip()
        name = str(item.get("name", "") or kid or "Community Kit").strip()
        if not kid:
            kid = name.lower().replace(" ", "_")
        raw_tags = item.get("tags", [])
        tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        cleaned.append({
            "id": kid,
            "name": name,
            "author": str(item.get("author", "Community") or "Community"),
            "version": str(item.get("version", "1.0") or "1.0"),
            "min_slicut_version": str(item.get("min_slicut_version", "3.2.0") or "3.2.0"),
            "license": str(item.get("license", "CC-BY-4.0") or "CC-BY-4.0"),
            "color": str(item.get("color", "#E53935") or "#E53935"),
            "tags": tags,
            "description": str(item.get("description", "") or ""),
            "download_url": url,
            "sha256": str(item.get("sha256", "") or "").strip().lower(),
            "size_bytes": int(item.get("size_bytes", 0) or 0),
        })
    return cleaned


def verify_sha256(filepath: str | Path, expected_hex: str) -> bool:
    """Verifies a downloaded file's SHA-256 hex digest. Empty expected_hex skips verification."""
    exp = (expected_hex or "").strip().lower()
    if not exp:
        return True
    h = hashlib.sha256()
    with open(filepath, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower() == exp


def get_kit_install_status(entry: dict, installed_kits: list[dict]) -> str:
    """Returns 'not_installed', 'installed', or 'update_available' for a catalog entry."""
    eid = str(entry.get("id", ""))
    ever = str(entry.get("version", "1.0"))
    for k in (installed_kits or []):
        if str(k.get("id", "")) == eid:
            cur_ver = str(k.get("version", "1.0"))
            if compare_versions(ever, cur_ver) > 0:
                return "update_available"
            return "installed"
    return "not_installed"


try:
    from PySide6.QtCore import Qt, QThread, Signal
    from PySide6.QtWidgets import (
        QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QMessageBox, QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget,
    )

    class CatalogFetchWorker(QThread):
        fetched = Signal(list)
        failed = Signal(str)

        def __init__(self, catalog_url: str):
            super().__init__()
            self.catalog_url = catalog_url.strip()

        def run(self):
            ok, err = validate_kit_download_url(self.catalog_url)
            if not ok:
                self.failed.emit(err)
                return
            try:
                req = urllib.request.Request(
                    self.catalog_url,
                    headers={"User-Agent": f"SliCut/{CONFIG.get('APP_VERSION', '3.9.0')}"},
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read(2 * 1024 * 1024)  # 2 MB cap for catalog JSON
                data = json.loads(raw.decode("utf-8"))
                kits = validate_catalog_data(data)
                self.fetched.emit(kits)
            except Exception as exc:
                self.failed.emit(f"Could not fetch catalog:\n{exc}")

    class KitDownloadInstallWorker(QThread):
        progress = Signal(int)
        status_text = Signal(str)
        installed_ok = Signal(dict)
        failed = Signal(str)

        def __init__(self, kit_manager, url: str, expected_sha256: str = "", label: str = "Kit"):
            super().__init__()
            self.km = kit_manager
            self.url = url.strip()
            self.expected_sha256 = (expected_sha256 or "").strip().lower()
            self.label = label
            self._cancelled = False

        def cancel(self):
            self._cancelled = True

        def run(self):
            ok, err = validate_kit_download_url(self.url)
            if not ok:
                self.failed.emit(err)
                return
            max_bytes = int(CONFIG.get("MAX_KIT_UNCOMPRESSED_MB", 250)) * 1024 * 1024
            tmp_file = Path(tempfile.gettempdir()) / f"slicut_dl_kit_{abs(hash(self.url)) % 1000000}.slicutpack"
            try:
                self.status_text.emit(f"Downloading {self.label}...")
                req = urllib.request.Request(
                    self.url,
                    headers={"User-Agent": f"SliCut/{CONFIG.get('APP_VERSION', '3.9.0')}"},
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    try:
                        total = int(resp.headers.get("Content-Length", 0) or 0)
                    except ValueError:
                        total = 0
                    if total and total > max_bytes:
                        raise ValueError(f"Kit archive exceeds max size limit ({max_bytes // (1024 * 1024)} MB).")
                    read_b = 0
                    with open(tmp_file, "wb") as out:
                        while not self._cancelled:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            read_b += len(chunk)
                            if read_b > max_bytes:
                                raise ValueError(f"Kit download exceeded max size limit ({max_bytes // (1024 * 1024)} MB).")
                            out.write(chunk)
                            if total > 0:
                                self.progress.emit(min(90, int((read_b / total) * 90)))

                if self._cancelled:
                    self.failed.emit("Download cancelled.")
                    return

                if self.expected_sha256:
                    self.status_text.emit("Verifying SHA-256 checksum...")
                    if not verify_sha256(tmp_file, self.expected_sha256):
                        raise ValueError("SHA-256 checksum mismatch! Aborted installation for safety.")

                self.status_text.emit("Validating and installing kit atomically...")
                self.progress.emit(95)
                kit = self.km.import_kit_archive(str(tmp_file), allow_overwrite=True)
                self.progress.emit(100)
                self.installed_ok.emit(kit)
            except Exception as exc:
                self.failed.emit(str(exc))
            finally:
                try:
                    if tmp_file.exists():
                        tmp_file.unlink()
                except OSError:
                    pass

    class CommunityKitsDialog(QDialog):
        """Browse, search, and one-click install Community Creator Kits from a GitHub catalog or direct URL."""
        kit_installed = Signal()

        def __init__(self, kit_manager, settings_mgr, parent=None):
            super().__init__(parent)
            self.km = kit_manager
            self.settings = settings_mgr
            self._catalog: list[dict] = []
            self._fetch_worker = None
            self._dl_worker = None
            self.setWindowTitle("SliCut — Community Kits Browser")
            self.resize(740, 580)
            self._build_ui()
            self._fetch_catalog()

        def _build_ui(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(16, 14, 16, 14)
            root.setSpacing(10)

            hdr = QLabel("Browse Community Creator Kits")
            hdr.setStyleSheet("font-size: 16px; font-weight: 800;")
            root.addWidget(hdr)

            # Catalog URL bar
            url_row = QHBoxLayout()
            url_row.addWidget(QLabel("Catalog:"))
            self.edit_catalog_url = QLineEdit(
                self.settings.data.get("community_kits_url", CONFIG["COMMUNITY_KITS_CATALOG_URL"])
            )
            self.edit_catalog_url.setPlaceholderText("https://raw.githubusercontent.com/.../catalog.json")
            self.btn_refresh = QPushButton("Refresh")
            self.btn_refresh.setObjectName("PrimaryBtn")
            self.btn_refresh.clicked.connect(self._fetch_catalog)
            url_row.addWidget(self.edit_catalog_url, 1)
            url_row.addWidget(self.btn_refresh)
            root.addLayout(url_row)

            # Search & Tag Filter
            flt_row = QHBoxLayout()
            self.edit_search = QLineEdit()
            self.edit_search.setPlaceholderText("Search community kits by name, author, or tag...")
            self.edit_search.textChanged.connect(self._rebuild_cards)
            self.combo_tag = QComboBox()
            self.combo_tag.addItem("All Tags")
            self.combo_tag.currentTextChanged.connect(self._rebuild_cards)
            flt_row.addWidget(self.edit_search, 1)
            flt_row.addWidget(self.combo_tag)
            root.addLayout(flt_row)

            # Scrollable Cards Area
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.cards_host = QWidget()
            self.cards_lay = QVBoxLayout(self.cards_host)
            self.cards_lay.setContentsMargins(4, 4, 4, 4)
            self.cards_lay.setSpacing(8)
            self.scroll.setWidget(self.cards_host)
            root.addWidget(self.scroll, 1)

            # Direct .slicutpack URL Install bar
            direct_card = QFrame()
            direct_card.setObjectName("SubCard")
            dl = QHBoxLayout(direct_card)
            dl.setContentsMargins(10, 8, 10, 8)
            dl.addWidget(QLabel("Direct .slicutpack URL:"))
            self.edit_direct_url = QLineEdit()
            self.edit_direct_url.setPlaceholderText("Paste any GitHub Release or direct .slicutpack link...")
            self.btn_direct_install = QPushButton("Install URL")
            self.btn_direct_install.setObjectName("PrimaryBtn")
            self.btn_direct_install.clicked.connect(self._install_direct_url)
            dl.addWidget(self.edit_direct_url, 1)
            dl.addWidget(self.btn_direct_install)
            root.addWidget(direct_card)

            # Progress + Status Footer
            self.prog = QProgressBar()
            self.prog.setRange(0, 100)
            self.prog.setValue(0)
            self.prog.setVisible(False)
            root.addWidget(self.prog)

            foot = QHBoxLayout()
            self.lbl_status = QLabel("Ready.")
            self.lbl_status.setStyleSheet("color: #8A909E; font-size: 11px;")
            btn_close = QPushButton("Close")
            btn_close.clicked.connect(self.accept)
            foot.addWidget(self.lbl_status, 1)
            foot.addWidget(btn_close)
            root.addLayout(foot)

        def _fetch_catalog(self):
            url = self.edit_catalog_url.text().strip()
            if not url:
                return
            self.settings.data["community_kits_url"] = url
            self.settings.save()
            self.btn_refresh.setEnabled(False)
            self.lbl_status.setText("Fetching community kits catalog...")
            self._fetch_worker = CatalogFetchWorker(url)
            self._fetch_worker.fetched.connect(self._on_catalog_fetched)
            self._fetch_worker.failed.connect(self._on_catalog_failed)
            self._fetch_worker.start()

        def _on_catalog_fetched(self, kits: list):
            self.btn_refresh.setEnabled(True)
            self._catalog = list(kits)
            tags = sorted({t for k in kits for t in k.get("tags", [])})
            self.combo_tag.blockSignals(True)
            self.combo_tag.clear()
            self.combo_tag.addItem("All Tags")
            for t in tags:
                self.combo_tag.addItem(t)
            self.combo_tag.blockSignals(False)
            self.lbl_status.setText(f"Loaded {len(kits)} community kit(s).")
            self._rebuild_cards()

        def _on_catalog_failed(self, err: str):
            self.btn_refresh.setEnabled(True)
            self._catalog = []
            self.lbl_status.setText("Catalog unavailable (offline or not published yet). You can still install via Direct URL below.")
            self._rebuild_cards(error_note=err)

        def _rebuild_cards(self, error_note: str = ""):
            while self.cards_lay.count():
                it = self.cards_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()

            q = self.edit_search.text().strip().lower()
            tag = self.combo_tag.currentText()
            filtered = [
                k for k in self._catalog
                if (tag == "All Tags" or tag in k.get("tags", []))
                and (
                    not q
                    or q in k["name"].lower()
                    or q in k.get("author", "").lower()
                    or q in k.get("description", "").lower()
                    or any(q in t.lower() for t in k.get("tags", []))
                )
            ]

            if not filtered:
                box = QFrame()
                box.setObjectName("SubCard")
                bl = QVBoxLayout(box)
                bl.setContentsMargins(14, 14, 14, 14)
                msg = (
                    "No community kits loaded from this catalog URL yet.\n\n"
                    "• To host your own free catalog: create a public GitHub repo with a catalog.json file and upload .slicutpack files under GitHub Releases (up to 2 GiB per file).\n"
                    "• Use 'Build Kit -> Copy catalog.json Entry' in SliCut to generate entries automatically.\n"
                    "• Or paste any direct .slicutpack link in the bar below to install immediately."
                )
                if error_note:
                    msg += f"\n\nDetails: {error_note}"
                lbl = QLabel(msg)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("color: #8A909E; font-size: 12px;")
                bl.addWidget(lbl)
                self.cards_lay.addWidget(box)
                self.cards_lay.addStretch()
                return

            for entry in filtered:
                self.cards_lay.addWidget(self._make_entry_card(entry))
            self.cards_lay.addStretch()

        def _make_entry_card(self, entry: dict) -> QFrame:
            accent = entry.get("color", "#E53935")
            card = QFrame()
            card.setObjectName("SubCard")
            card.setStyleSheet(f"QFrame#SubCard {{ border-left: 4px solid {accent}; }}")
            lay = QHBoxLayout(card)
            lay.setContentsMargins(12, 10, 12, 10)
            lay.setSpacing(10)

            info = QVBoxLayout()
            info.setSpacing(3)
            title = QLabel(f"{entry['name']}  (v{entry['version']})")
            title.setStyleSheet("font-weight: 700; font-size: 13px;")
            meta = QLabel(f"by {entry['author']}  •  {entry['license']}  •  Requires SliCut {entry['min_slicut_version']}+")
            meta.setStyleSheet("color: #707786; font-size: 10px;")
            desc = QLabel(entry.get("description", ""))
            desc.setWordWrap(True)
            desc.setStyleSheet("color: #B0B6C3; font-size: 11px;")
            info.addWidget(title)
            info.addWidget(meta)
            if entry.get("description"):
                info.addWidget(desc)
            if entry.get("tags"):
                t_lbl = QLabel("  ".join(f"#{t}" for t in entry["tags"][:6]))
                t_lbl.setStyleSheet(f"color: {accent}; font-size: 10px; font-weight: 700;")
                info.addWidget(t_lbl)
            lay.addLayout(info, 1)

            status = get_kit_install_status(entry, self.km.kits)
            btn = QPushButton()
            btn.setMinimumWidth(112)
            if status == "installed":
                btn.setText("Installed")
                btn.setEnabled(False)
            elif status == "update_available":
                btn.setText(f"Update v{entry['version']}")
                btn.setObjectName("PrimaryBtn")
                btn.clicked.connect(lambda _, e=entry: self._start_download(e["download_url"], e.get("sha256", ""), e["name"]))
            else:
                btn.setText("Install")
                btn.setObjectName("PrimaryBtn")
                btn.clicked.connect(lambda _, e=entry: self._start_download(e["download_url"], e.get("sha256", ""), e["name"]))
            lay.addWidget(btn)
            return card

        def _install_direct_url(self):
            url = self.edit_direct_url.text().strip()
            if not url:
                QMessageBox.information(self, "Enter URL", "Paste a direct .slicutpack URL first.")
                return
            self._start_download(url, "", Path(urllib.parse.urlparse(url).path).name or "Creator Kit")

        def _start_download(self, url: str, sha256: str, label: str):
            if self._dl_worker and self._dl_worker.isRunning():
                return
            self.prog.setVisible(True)
            self.prog.setValue(0)
            self.btn_direct_install.setEnabled(False)
            self._dl_worker = KitDownloadInstallWorker(self.km, url, expected_sha256=sha256, label=label)
            self._dl_worker.progress.connect(self.prog.setValue)
            self._dl_worker.status_text.connect(self.lbl_status.setText)
            self._dl_worker.installed_ok.connect(self._on_installed_ok)
            self._dl_worker.failed.connect(self._on_install_failed)
            self._dl_worker.start()

        def _on_installed_ok(self, kit: dict):
            self.btn_direct_install.setEnabled(True)
            self.prog.setVisible(False)
            self.lbl_status.setText(f"Installed '{kit['name']}' (v{kit.get('version', '1.0')})!")
            self.kit_installed.emit()
            self._rebuild_cards()
            QMessageBox.information(self, "Kit Installed", f"Successfully installed Creator Kit:\n{kit['name']}")

        def _on_install_failed(self, err: str):
            self.btn_direct_install.setEnabled(True)
            self.prog.setVisible(False)
            self.lbl_status.setText("Kit install failed.")
            QMessageBox.warning(self, "Kit Install Failed", err)
except Exception:
    CommunityKitsDialog = None
