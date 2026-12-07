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
        thumb_url = ""
        for tk in ("thumbnail_url", "thumbnail", "cover_url", "preview_url", "image_url"):
            cand = str(item.get(tk, "") or "").strip()
            if cand and validate_kit_download_url(cand)[0]:
                thumb_url = cand
                break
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
            "thumbnail_url": thumb_url,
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


def _fmt_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return ""


try:
    from PySide6.QtCore import Qt, QThread, Signal
    from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
    from PySide6.QtWidgets import (
        QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
        QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
        QStackedWidget, QVBoxLayout, QWidget,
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
                    headers={"User-Agent": f"SliCut/{CONFIG.get('APP_VERSION', '4.2.0')}"},
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read(2 * 1024 * 1024)  # 2 MB cap for catalog JSON
                data = json.loads(raw.decode("utf-8"))
                kits = validate_catalog_data(data)
                self.fetched.emit(kits)
            except Exception as exc:
                self.failed.emit(f"Could not fetch catalog:\n{exc}")

    class ThumbnailBatchWorker(QThread):
        thumb_ready = Signal(str, bytes)

        def __init__(self, items: list[tuple[str, str]]):
            super().__init__()
            self.items = list(items)
            self._stop = False

        def stop(self):
            self._stop = True

        def run(self):
            for kid, url in self.items:
                if self._stop:
                    return
                if not url or not validate_kit_download_url(url)[0]:
                    continue
                try:
                    req = urllib.request.Request(
                        url,
                        headers={"User-Agent": f"SliCut/{CONFIG.get('APP_VERSION', '4.2.0')}"},
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        raw = resp.read(2 * 1024 * 1024)
                    if raw and not self._stop:
                        self.thumb_ready.emit(kid, raw)
                except Exception:
                    continue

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
                    headers={"User-Agent": f"SliCut/{CONFIG.get('APP_VERSION', '4.2.0')}"},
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

    def _make_fallback_banner(title: str, accent_hex: str, width: int = 360, height: int = 160) -> QPixmap:
        pm = QPixmap(width, height)
        pm.fill(QColor("#0F1116"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        acc = QColor(accent_hex if QColor(accent_hex).isValid() else "#E53935")
        grad = QLinearGradient(0, 0, width, height)
        grad.setColorAt(0.0, acc.darker(260))
        grad.setColorAt(0.65, QColor("#141720"))
        grad.setColorAt(1.0, QColor("#0B0C10"))
        p.fillRect(0, 0, width, height, grad)
        p.fillRect(0, height - 4, width, 4, acc)
        p.setPen(QColor("#F5F6FA"))
        p.setFont(QFont("Inter", 14, QFont.Bold))
        p.drawText(pm.rect().adjusted(16, 12, -16, -12), Qt.AlignCenter | Qt.TextWordWrap, title)
        p.end()
        return pm

    class KitGridCard(QFrame):
        """Compact visual kit tile showing thumbnail, title, author, and status badge."""
        clicked = Signal(dict)

        def __init__(self, entry: dict, status: str, pixmap: QPixmap | None = None, parent=None):
            super().__init__(parent)
            self.entry = entry
            self._accent = entry.get("color", "#E53935")
            self.setObjectName("SubCard")
            self.setCursor(Qt.PointingHandCursor)
            self.setFixedHeight(228)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.setStyleSheet(
                f"QFrame#SubCard {{ border: 1px solid #2A2E38; border-radius: 10px; }}"
                f"QFrame#SubCard:hover {{ border: 1.5px solid {self._accent}; }}"
            )

            lay = QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 10)
            lay.setSpacing(8)

            self.lbl_thumb = QLabel()
            self.lbl_thumb.setFixedHeight(126)
            self.lbl_thumb.setAlignment(Qt.AlignCenter)
            self.lbl_thumb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.lbl_thumb.setStyleSheet(
                "background-color: #0D0F14; border-top-left-radius: 9px; border-top-right-radius: 9px;"
            )
            self.set_thumbnail(pixmap)
            lay.addWidget(self.lbl_thumb)

            body = QVBoxLayout()
            body.setContentsMargins(12, 0, 12, 0)
            body.setSpacing(4)

            title = QLabel(entry["name"])
            title.setStyleSheet("font-weight: 700; font-size: 13px;")
            title.setWordWrap(False)
            body.addWidget(title)

            meta_row = QHBoxLayout()
            meta_row.setContentsMargins(0, 0, 0, 0)
            meta_row.setSpacing(6)

            meta = QLabel(f"v{entry['version']}  •  {entry['author']}")
            meta.setStyleSheet("color: #8A909E; font-size: 11px;")
            meta_row.addWidget(meta, 1)

            badge = QLabel()
            if status == "installed":
                badge.setText("Installed")
                badge.setStyleSheet(
                    "background-color: #163329; color: #10B981; font-size: 10px; font-weight: 700; "
                    "padding: 2px 8px; border-radius: 9px;"
                )
            elif status == "update_available":
                badge.setText("Update")
                badge.setStyleSheet(
                    "background-color: #3D2812; color: #F59E0B; font-size: 10px; font-weight: 700; "
                    "padding: 2px 8px; border-radius: 9px;"
                )
            else:
                badge.setText("Get")
                badge.setStyleSheet(
                    f"background-color: {self._accent}; color: #FFFFFF; font-size: 10px; font-weight: 700; "
                    "padding: 2px 9px; border-radius: 9px;"
                )
            meta_row.addWidget(badge)
            body.addLayout(meta_row)

            tags = entry.get("tags", [])
            tag_lbl = QLabel("  ".join(f"#{t}" for t in tags[:3]) if tags else "Click for details")
            tag_lbl.setStyleSheet(f"color: {self._accent if tags else '#707786'}; font-size: 10px; font-weight: 600;")
            body.addWidget(tag_lbl)

            lay.addLayout(body)

        def set_thumbnail(self, pm: QPixmap | None):
            if pm and not pm.isNull():
                scaled = pm.scaled(360, 126, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                self.lbl_thumb.setPixmap(scaled)
            else:
                self.lbl_thumb.setPixmap(_make_fallback_banner(self.entry["name"], self._accent, 360, 126))

        def mousePressEvent(self, event):
            if event.button() == Qt.LeftButton:
                self.clicked.emit(self.entry)
            super().mousePressEvent(event)

    class CommunityKitsDialog(QDialog):
        """Browse, search, preview details, and one-click install Community Creator Kits."""
        kit_installed = Signal()

        def __init__(self, kit_manager, settings_mgr, parent=None):
            super().__init__(parent)
            self.km = kit_manager
            self.settings = settings_mgr
            self._catalog: list[dict] = []
            self._thumb_cache: dict[str, QPixmap] = {}
            self._card_widgets: dict[str, KitGridCard] = {}
            self._active_detail_entry: dict | None = None
            self._last_cols = 0
            self._fetch_worker = None
            self._thumb_worker = None
            self._dl_worker = None
            self.setWindowTitle("SliCut — Community Kits Browser")
            self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint)
            self.resize(940, 660)
            self._build_ui()
            self._fetch_catalog()

        def _build_ui(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(18, 16, 18, 14)
            root.setSpacing(10)

            # Top Header + Compact Toolbar
            top_row = QHBoxLayout()
            top_row.setSpacing(8)
            hdr = QLabel("Community Creator Kits")
            hdr.setStyleSheet("font-size: 18px; font-weight: 800;")
            top_row.addWidget(hdr)
            top_row.addStretch()

            self.btn_toggle_sources = QPushButton("Catalog & Direct URL")
            self.btn_toggle_sources.setCheckable(True)
            self.btn_toggle_sources.toggled.connect(self._toggle_sources_bar)
            self.btn_refresh = QPushButton("Refresh")
            self.btn_refresh.setObjectName("PrimaryBtn")
            self.btn_refresh.clicked.connect(self._fetch_catalog)
            top_row.addWidget(self.btn_toggle_sources)
            top_row.addWidget(self.btn_refresh)
            root.addLayout(top_row)

            # Collapsible Sources Bar (Catalog URL + Direct .slicutpack URL)
            self.sources_card = QFrame()
            self.sources_card.setObjectName("SubCard")
            sl = QVBoxLayout(self.sources_card)
            sl.setContentsMargins(12, 10, 12, 10)
            sl.setSpacing(8)

            url_row = QHBoxLayout()
            url_row.addWidget(QLabel("Catalog URL:"))
            self.edit_catalog_url = QLineEdit(
                self.settings.data.get("community_kits_url", CONFIG["COMMUNITY_KITS_CATALOG_URL"])
            )
            self.edit_catalog_url.setPlaceholderText("https://raw.githubusercontent.com/.../catalog.json")
            url_row.addWidget(self.edit_catalog_url, 1)
            sl.addLayout(url_row)

            direct_row = QHBoxLayout()
            direct_row.addWidget(QLabel("Direct .slicutpack:"))
            self.edit_direct_url = QLineEdit()
            self.edit_direct_url.setPlaceholderText("Paste any GitHub Release or direct .slicutpack link...")
            self.btn_direct_install = QPushButton("Install URL")
            self.btn_direct_install.setObjectName("PrimaryBtn")
            self.btn_direct_install.clicked.connect(self._install_direct_url)
            direct_row.addWidget(self.edit_direct_url, 1)
            direct_row.addWidget(self.btn_direct_install)
            sl.addLayout(direct_row)

            self.sources_card.setVisible(False)
            root.addWidget(self.sources_card)

            # Stacked Content: Page 0 = Grid Browser, Page 1 = Expanded Kit Detail View
            self.stack = QStackedWidget()
            self.stack.addWidget(self._build_grid_page())
            self.stack.addWidget(self._build_detail_page())
            root.addWidget(self.stack, 1)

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

        def _build_grid_page(self) -> QWidget:
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)

            # Single-Row Search & Tag Filter
            flt_row = QHBoxLayout()
            flt_row.setSpacing(8)
            self.edit_search = QLineEdit()
            self.edit_search.setPlaceholderText("Search kits by name, author, or tag...")
            self.edit_search.textChanged.connect(self._rebuild_cards)
            self.combo_tag = QComboBox()
            self.combo_tag.setMinimumWidth(130)
            self.combo_tag.addItem("All Tags")
            self.combo_tag.currentTextChanged.connect(self._rebuild_cards)
            flt_row.addWidget(self.edit_search, 1)
            flt_row.addWidget(self.combo_tag)
            lay.addLayout(flt_row)

            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.cards_host = QWidget()
            self.cards_grid = QGridLayout(self.cards_host)
            self.cards_grid.setContentsMargins(2, 2, 2, 2)
            self.cards_grid.setSpacing(12)
            self.scroll.setWidget(self.cards_host)
            lay.addWidget(self.scroll, 1)
            return page

        def _build_detail_page(self) -> QWidget:
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)

            nav = QHBoxLayout()
            btn_back = QPushButton("← Back to Kits")
            btn_back.clicked.connect(self._show_grid_view)
            nav.addWidget(btn_back)
            nav.addStretch()
            lay.addLayout(nav)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body_host = QWidget()
            bl = QVBoxLayout(body_host)
            bl.setContentsMargins(2, 2, 2, 2)
            bl.setSpacing(14)

            detail_card = QFrame()
            detail_card.setObjectName("SubCard")
            dl = QVBoxLayout(detail_card)
            dl.setContentsMargins(18, 18, 18, 18)
            dl.setSpacing(12)

            self.lbl_detail_banner = QLabel()
            self.lbl_detail_banner.setFixedHeight(220)
            self.lbl_detail_banner.setAlignment(Qt.AlignCenter)
            self.lbl_detail_banner.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.lbl_detail_banner.setStyleSheet("background-color: #0D0F14; border-radius: 8px;")
            dl.addWidget(self.lbl_detail_banner)

            title_row = QHBoxLayout()
            tcol = QVBoxLayout()
            tcol.setSpacing(3)
            self.lbl_detail_title = QLabel("")
            self.lbl_detail_title.setStyleSheet("font-size: 20px; font-weight: 800;")
            self.lbl_detail_meta = QLabel("")
            self.lbl_detail_meta.setStyleSheet("color: #8A909E; font-size: 12px;")
            tcol.addWidget(self.lbl_detail_title)
            tcol.addWidget(self.lbl_detail_meta)
            title_row.addLayout(tcol, 1)

            self.btn_detail_install = QPushButton("Install Kit")
            self.btn_detail_install.setObjectName("PrimaryBtn")
            self.btn_detail_install.setMinimumHeight(40)
            self.btn_detail_install.setMinimumWidth(150)
            self.btn_detail_install.clicked.connect(self._install_active_detail)
            title_row.addWidget(self.btn_detail_install)
            dl.addLayout(title_row)

            self.lbl_detail_desc = QLabel("")
            self.lbl_detail_desc.setWordWrap(True)
            self.lbl_detail_desc.setStyleSheet("color: #D2D6E0; font-size: 13px; line-height: 1.4;")
            dl.addWidget(self.lbl_detail_desc)

            self.lbl_detail_tags = QLabel("")
            self.lbl_detail_tags.setWordWrap(True)
            dl.addWidget(self.lbl_detail_tags)

            self.lbl_detail_extra = QLabel("")
            self.lbl_detail_extra.setWordWrap(True)
            self.lbl_detail_extra.setStyleSheet("color: #707786; font-size: 11px;")
            dl.addWidget(self.lbl_detail_extra)

            bl.addWidget(detail_card)
            bl.addStretch()
            scroll.setWidget(body_host)
            lay.addWidget(scroll, 1)
            return page

        def _toggle_sources_bar(self, checked: bool):
            self.sources_card.setVisible(bool(checked))

        def _compute_grid_cols(self) -> int:
            w = max(400, self.width())
            if w >= 1220:
                return 4
            if w >= 880:
                return 3
            return 2

        def resizeEvent(self, event):
            super().resizeEvent(event)
            cols = self._compute_grid_cols()
            if cols != self._last_cols and self._catalog:
                self._rebuild_cards()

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
            self.lbl_status.setText(f"Loaded {len(kits)} community kit(s). Click any kit for details.")
            self._rebuild_cards()
            self._start_thumb_downloads(kits)

        def _start_thumb_downloads(self, kits: list[dict]):
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_worker.stop()
                self._thumb_worker.wait(200)
            pending = [
                (k["id"], k.get("thumbnail_url", ""))
                for k in kits
                if k.get("thumbnail_url") and k["id"] not in self._thumb_cache
            ]
            if not pending:
                return
            self._thumb_worker = ThumbnailBatchWorker(pending)
            self._thumb_worker.thumb_ready.connect(self._on_thumb_ready)
            self._thumb_worker.start()

        def _on_thumb_ready(self, kid: str, raw_bytes: bytes):
            pm = QPixmap()
            if not pm.loadFromData(raw_bytes):
                return
            self._thumb_cache[kid] = pm
            card = self._card_widgets.get(kid)
            if card is not None:
                card.set_thumbnail(pm)
            if self._active_detail_entry and self._active_detail_entry.get("id") == kid:
                self._update_detail_banner(self._active_detail_entry)

        def _on_catalog_failed(self, err: str):
            self.btn_refresh.setEnabled(True)
            self._catalog = []
            self.lbl_status.setText("Catalog unavailable. Click 'Catalog & Direct URL' above to paste a direct link.")
            self._rebuild_cards(error_note=err)

        def _rebuild_cards(self, error_note: str = ""):
            self._card_widgets.clear()
            while self.cards_grid.count():
                it = self.cards_grid.takeAt(0)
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
                bl.setContentsMargins(16, 16, 16, 16)
                msg = (
                    "No community kits matched or loaded.\n\n"
                    "• Click 'Catalog & Direct URL' above to change the catalog URL or paste a direct .slicutpack link.\n"
                    "• Use 'Build Kit -> Copy catalog.json Entry' in SliCut to publish your own kits."
                )
                if error_note:
                    msg += f"\n\nDetails: {error_note}"
                lbl = QLabel(msg)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("color: #8A909E; font-size: 12px;")
                bl.addWidget(lbl)
                self.cards_grid.addWidget(box, 0, 0, 1, 2)
                self.cards_grid.setRowStretch(1, 1)
                return

            cols = self._compute_grid_cols()
            self._last_cols = cols
            for c in range(cols):
                self.cards_grid.setColumnStretch(c, 1)

            for idx, entry in enumerate(filtered):
                status = get_kit_install_status(entry, self.km.kits)
                pm = self._thumb_cache.get(entry["id"])
                card = KitGridCard(entry, status, pixmap=pm)
                card.clicked.connect(self._open_detail_view)
                self._card_widgets[entry["id"]] = card
                self.cards_grid.addWidget(card, idx // cols, idx % cols)

            self.cards_grid.setRowStretch((len(filtered) // cols) + 1, 1)

        def _update_detail_banner(self, entry: dict):
            pm = self._thumb_cache.get(entry["id"])
            if pm and not pm.isNull():
                self.lbl_detail_banner.setPixmap(
                    pm.scaled(760, 220, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                )
            else:
                self.lbl_detail_banner.setPixmap(
                    _make_fallback_banner(entry["name"], entry.get("color", "#E53935"), 760, 220)
                )

        def _open_detail_view(self, entry: dict):
            self._active_detail_entry = entry
            accent = entry.get("color", "#E53935")
            self._update_detail_banner(entry)
            self.lbl_detail_title.setText(f"{entry['name']}  (v{entry['version']})")

            meta_parts = [
                f"by {entry['author']}",
                entry["license"],
                f"Requires SliCut {entry['min_slicut_version']}+",
            ]
            sz = _fmt_size(entry.get("size_bytes", 0))
            if sz:
                meta_parts.append(sz)
            self.lbl_detail_meta.setText("  •  ".join(meta_parts))

            self.lbl_detail_desc.setText(entry.get("description") or "No description provided.")
            tags = entry.get("tags", [])
            self.lbl_detail_tags.setText("  ".join(f"#{t}" for t in tags))
            self.lbl_detail_tags.setStyleSheet(f"color: {accent}; font-size: 12px; font-weight: 700;")

            sha = entry.get("sha256", "")
            sha_txt = f"SHA-256 verified ({sha[:16]}...)" if sha else "Direct download"
            self.lbl_detail_extra.setText(f"Kit ID: {entry['id']}  •  {sha_txt}")

            status = get_kit_install_status(entry, self.km.kits)
            if status == "installed":
                self.btn_detail_install.setText("Installed (Reinstall)")
                self.btn_detail_install.setEnabled(True)
            elif status == "update_available":
                self.btn_detail_install.setText(f"Update to v{entry['version']}")
                self.btn_detail_install.setEnabled(True)
            else:
                self.btn_detail_install.setText("Install Kit")
                self.btn_detail_install.setEnabled(True)

            self.stack.setCurrentIndex(1)

        def _show_grid_view(self):
            self._active_detail_entry = None
            self.stack.setCurrentIndex(0)

        def _install_active_detail(self):
            if not self._active_detail_entry:
                return
            e = self._active_detail_entry
            self._start_download(e["download_url"], e.get("sha256", ""), e["name"])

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
            self.btn_detail_install.setEnabled(False)
            self._dl_worker = KitDownloadInstallWorker(self.km, url, expected_sha256=sha256, label=label)
            self._dl_worker.progress.connect(self.prog.setValue)
            self._dl_worker.status_text.connect(self.lbl_status.setText)
            self._dl_worker.installed_ok.connect(self._on_installed_ok)
            self._dl_worker.failed.connect(self._on_install_failed)
            self._dl_worker.start()

        def _on_installed_ok(self, kit: dict):
            self.btn_direct_install.setEnabled(True)
            self.btn_detail_install.setEnabled(True)
            self.prog.setVisible(False)
            self.lbl_status.setText(f"Installed '{kit['name']}' (v{kit.get('version', '1.0')})!")
            self.kit_installed.emit()
            self._rebuild_cards()
            if self._active_detail_entry:
                self._open_detail_view(self._active_detail_entry)
            QMessageBox.information(self, "Kit Installed", f"Successfully installed Creator Kit:\n{kit['name']}")

        def _on_install_failed(self, err: str):
            self.btn_direct_install.setEnabled(True)
            self.btn_detail_install.setEnabled(True)
            self.prog.setVisible(False)
            self.lbl_status.setText("Kit install failed.")
            QMessageBox.warning(self, "Kit Install Failed", err)

        def closeEvent(self, event):
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_worker.stop()
                self._thumb_worker.wait(200)
            super().closeEvent(event)
except Exception:
    CommunityKitsDialog = None
