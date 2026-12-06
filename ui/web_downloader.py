# slicut/ui/web_downloader.py
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)
from config import CONFIG

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    WEBENGINE_AVAILABLE = True
except Exception:
    QWebEngineView = None
    WEBENGINE_AVAILABLE = False

DEFAULT_BOOKMARKS = [
    {"name": "YouTube Audio Library", "url": "https://studio.youtube.com/channel/UC/music"},
    {"name": "Pixabay (Free Videos & PNGs)", "url": "https://pixabay.com"},
    {"name": "Pexels (Stock Footage)", "url": "https://www.pexels.com"},
    {"name": "Wikimedia Commons", "url": "https://commons.wikimedia.org"},
    {"name": "Freesound (SFX)", "url": "https://freesound.org"},
]



DIRECT_ALLOWED_EXTS = {
    ".mp4", ".mov", ".mkv", ".webm",
    ".mp3", ".wav", ".ogg", ".flac", ".m4a",
    ".png", ".jpg", ".jpeg", ".webp",
}

DIRECT_ALLOWED_MIME_PREFIXES = ("video/", "audio/", "image/")
DIRECT_BLOCKED_MIMES = (
    "text/html", "text/javascript", "application/javascript",
    "application/x-executable", "application/x-msdownload", "application/x-sh",
)


def validate_direct_download_url(url: str) -> tuple[bool, str]:
    """Validates URL scheme and file extension for direct HTTP media downloads."""
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False, "Only http:// and https:// URLs are allowed for direct downloads."
    if not parsed.netloc:
        return False, "URL is missing a valid host name."
    ext = Path(urllib.parse.unquote(parsed.path)).suffix.lower()
    if ext and ext not in DIRECT_ALLOWED_EXTS:
        return False, f"File type '{ext}' is not in the allowed media list ({', '.join(sorted(DIRECT_ALLOWED_EXTS))})."
    return True, ""


def validate_direct_download_response(
    url: str,
    content_type: str,
    content_length: int,
    max_bytes: int | None = None,
) -> tuple[bool, str]:
    """Validates HTTP response Content-Type, Content-Length, and extension before saving."""
    ok, err = validate_direct_download_url(url)
    if not ok:
        return False, err

    limit = (
        int(max_bytes)
        if max_bytes is not None
        else int(CONFIG.get("MAX_DIRECT_DOWNLOAD_MB", 250)) * 1024 * 1024
    )
    if content_length and content_length > limit:
        return False, f"File exceeds maximum direct download size ({limit // (1024 * 1024)} MB)."

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in DIRECT_BLOCKED_MIMES:
        return False, f"Blocked content type '{ct}'. Paste a direct media file URL instead of a webpage."

    ext = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).suffix.lower()
    if ct:
        is_media_mime = any(ct.startswith(p) for p in DIRECT_ALLOWED_MIME_PREFIXES)
        if not is_media_mime:
            if ct == "application/octet-stream" and ext in DIRECT_ALLOWED_EXTS:
                return True, ""
            return False, f"Unsupported Content-Type '{ct}'. Expected video, audio, or image media."
    elif ext not in DIRECT_ALLOWED_EXTS:
        return False, "Could not verify media type (missing Content-Type and allowed extension)."

    return True, ""


def load_bookmarks() -> list[dict]:
    p = Path(CONFIG["BOOKMARKS_PATH"])
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass
    return list(DEFAULT_BOOKMARKS)


def save_bookmarks(bookmarks: list[dict]):
    p = Path(CONFIG["BOOKMARKS_PATH"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(bookmarks, indent=2), encoding="utf-8")


def has_ytdlp() -> bool:
    return importlib.util.find_spec("yt_dlp") is not None or bool(shutil.which("yt-dlp"))


class MediaDownloadWorker(QThread):
    """Downloads video, audio, or direct image/media files to device storage and emits path for Media Bin import."""
    progress = Signal(int)
    status_text = Signal(str)
    finished_file = Signal(str)
    failed = Signal(str)

    def __init__(self, url: str, out_dir: str, mode: str = "auto"):
        super().__init__()
        self.url = url.strip()
        self.out_dir = Path(out_dir)
        self.mode = mode
        self._proc = None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _is_direct_media_url(self, u: str) -> bool:
        path = urllib.parse.urlparse(u).path.lower()
        exts = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".mp3", ".wav", ".ogg", ".flac", ".m4a", ".png", ".jpg", ".jpeg", ".webp", ".bmp")
        return any(path.endswith(e) for e in exts)

    def _download_direct(self):
        self.status_text.emit("Validating direct media URL...")
        ok, err = validate_direct_download_url(self.url)
        if not ok:
            raise ValueError(err)

        max_bytes = int(CONFIG.get("MAX_DIRECT_DOWNLOAD_MB", 250)) * 1024 * 1024
        req = urllib.request.Request(
            self.url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SliCut/3.7"},
        )
        parsed = urllib.parse.urlparse(self.url)
        raw_name = Path(urllib.parse.unquote(parsed.path)).name or "downloaded_media"
        raw_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)
        if "." not in raw_name:
            raw_name += ".mp4"
        dest = self.out_dir / raw_name
        stem, suf = dest.stem, dest.suffix
        counter = 1
        while dest.exists():
            dest = self.out_dir / f"{stem}_{counter}{suf}"
            counter += 1

        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                ct = resp.headers.get("Content-Type", "")
                try:
                    total = int(resp.headers.get("Content-Length", 0) or 0)
                except ValueError:
                    total = 0
                ok_resp, err_resp = validate_direct_download_response(self.url, ct, total, max_bytes=max_bytes)
                if not ok_resp:
                    raise ValueError(err_resp)

                self.status_text.emit("Downloading direct media file...")
                read_bytes = 0
                with open(dest, "wb") as f:
                    while not self._cancelled:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        read_bytes += len(chunk)
                        if read_bytes > max_bytes:
                            raise ValueError(f"Download exceeded maximum size limit ({max_bytes // (1024 * 1024)} MB).")
                        f.write(chunk)
                        if total > 0:
                            self.progress.emit(min(99, int((read_bytes / total) * 100)))
        except Exception:
            if dest.exists():
                dest.unlink(missing_ok=True)
            raise

        if self._cancelled:
            if dest.exists():
                dest.unlink(missing_ok=True)
            self.failed.emit("Download cancelled.")
            return
        self.progress.emit(100)
        self.finished_file.emit(str(dest))

    def run(self):
        if not self.url:
            self.failed.emit("Enter a valid website or media URL first.")
            return
        if not self.url.startswith(("http://", "https://")):
            self.url = "https://" + self.url

        self.out_dir.mkdir(parents=True, exist_ok=True)

        if self.mode == "direct" or self._is_direct_media_url(self.url):
            try:
                self._download_direct()
            except Exception as exc:
                self.failed.emit(f"Direct download failed: {exc}")
            return

        if not has_ytdlp():
            try:
                self._download_direct()
                return
            except Exception:
                self.failed.emit(
                    "yt-dlp is not installed for streaming sites.\n"
                    "Click 'Install yt-dlp' in the Web tab or paste a direct .mp4 / .mp3 / .png file URL."
                )
                return

        out_tpl = str(self.out_dir / "%(title).60s.%(ext)s")
        base_cmd = [sys.executable, "-m", "yt_dlp"] if importlib.util.find_spec("yt_dlp") else ["yt-dlp"]
        cmd = base_cmd + [
            "--newline",
            "--no-playlist",
            "-o", out_tpl,
            "--print", "after_move:filepath",
        ]
        if self.mode == "audio":
            cmd += ["-x", "--audio-format", "mp3"]
        else:
            cmd += ["-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b", "--merge-output-format", "mp4"]
        cmd.append(self.url)

        self.status_text.emit("Fetching media with yt-dlp...")
        pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
        final_path = ""
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            for line in self._proc.stdout:
                s = line.strip()
                m = pct_re.search(s)
                if m:
                    self.progress.emit(min(99, int(float(m.group(1)))))
                    self.status_text.emit(f"Downloading... {m.group(1)}%")
                elif s and Path(s).exists():
                    final_path = s
            rc = self._proc.wait()
            if self._cancelled:
                self.failed.emit("Download cancelled.")
                return
            if rc == 0 and final_path and Path(final_path).exists():
                self.progress.emit(100)
                self.finished_file.emit(final_path)
            elif rc == 0:
                files = sorted(self.out_dir.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
                if files:
                    self.progress.emit(100)
                    self.finished_file.emit(str(files[0]))
                else:
                    self.failed.emit("Download finished, but no output file was found.")
            else:
                self.failed.emit(f"yt-dlp exited with code {rc}. Check URL or update yt-dlp.")
        except Exception as exc:
            self.failed.emit(str(exc))


class WebDownloaderWidget(QWidget):
    """Web Browser & Built-in Media Downloader Tab."""
    media_downloaded = Signal(str)

    def __init__(self, settings_mgr, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.bookmarks = load_bookmarks()
        self._dl_worker = None
        self._pkg_worker = None
        self._build_ui()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        nav = QHBoxLayout()
        nav.setSpacing(4)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("Enter website or media URL (https://...)...")
        self.url_edit.returnPressed.connect(self._navigate_url)

        self.btn_go = QPushButton("Go")
        self.btn_go.setObjectName("PrimaryBtn")
        self.btn_go.setFixedWidth(42)
        self.btn_go.clicked.connect(self._navigate_url)

        self.btn_add_bm = QPushButton("+★")
        self.btn_add_bm.setFixedWidth(34)
        self.btn_add_bm.setToolTip("Save current URL to Bookmarks")
        self.btn_add_bm.clicked.connect(self._add_bookmark)

        self.btn_ext = QPushButton("↗")
        self.btn_ext.setFixedWidth(32)
        self.btn_ext.setToolTip("Open link in external browser")
        self.btn_ext.clicked.connect(self._open_external)

        nav.addWidget(self.url_edit, 1)
        nav.addWidget(self.btn_go)
        nav.addWidget(self.btn_add_bm)
        nav.addWidget(self.btn_ext)
        lay.addLayout(nav)

        bm_hdr = QHBoxLayout()
        bm_hdr.addWidget(QLabel("Saved Sites & Links:"))
        btn_del_bm = QPushButton("Remove")
        btn_del_bm.setObjectName("PillBtn")
        btn_del_bm.clicked.connect(self._remove_bookmark)
        bm_hdr.addStretch()
        bm_hdr.addWidget(btn_del_bm)
        lay.addLayout(bm_hdr)

        self.bm_list = QListWidget()
        self.bm_list.setMaximumHeight(110)
        self.bm_list.itemClicked.connect(self._on_bookmark_clicked)
        self._refresh_bookmarks()
        lay.addWidget(self.bm_list)

        if WEBENGINE_AVAILABLE:
            self.web_view = QWebEngineView()
            self.web_view.urlChanged.connect(lambda u: self.url_edit.setText(u.toString()))
            self.web_view.setUrl(QUrl(self.bookmarks[0]["url"] if self.bookmarks else "https://pixabay.com"))
            lay.addWidget(self.web_view, 1)
        else:
            self.web_view = None
            card = QFrame()
            card.setObjectName("SubCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 10, 10, 10)
            cl.setSpacing(6)
            lbl = QLabel(
                "Click any saved site above to open it, or paste any video/audio/image link "
                "below to download straight to your device & Media Bin."
            )
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #8A909E; font-size: 11px;")
            btn_paste = QPushButton("Paste URL from Clipboard")
            btn_paste.clicked.connect(self._paste_clipboard_url)
            cl.addWidget(lbl)
            cl.addWidget(btn_paste)
            lay.addWidget(card)

        dl_card = QFrame()
        dl_card.setObjectName("SubCard")
        dl = QVBoxLayout(dl_card)
        dl.setContentsMargins(10, 10, 10, 10)
        dl.setSpacing(6)

        hdr_row = QHBoxLayout()
        hdr_row.addWidget(QLabel("Inbuilt Media Downloader:"))
        self.btn_install_ytdlp = QPushButton("Install yt-dlp")
        self.btn_install_ytdlp.setObjectName("PillBtn")
        self.btn_install_ytdlp.setVisible(not has_ytdlp())
        self.btn_install_ytdlp.clicked.connect(self._install_ytdlp)
        hdr_row.addStretch()
        hdr_row.addWidget(self.btn_install_ytdlp)
        dl.addLayout(hdr_row)

        dir_row = QHBoxLayout()
        default_dir = self.settings.data.get("downloads_dir", CONFIG["DOWNLOADS_DIR"])
        self.dir_edit = QLineEdit(default_dir)
        self.dir_edit.setToolTip("Device folder where downloaded media files are saved")
        btn_dir = QPushButton("Folder...")
        btn_dir.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_dir)
        dl.addLayout(dir_row)

        fmt_row = QHBoxLayout()
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("Best Video (MP4)", "auto")
        self.fmt_combo.addItem("Audio Only (MP3)", "audio")
        self.fmt_combo.addItem("Direct File / Image", "direct")
        self.btn_download = QPushButton("Download to Bin & Device")
        self.btn_download.setObjectName("PrimaryBtn")
        self.btn_download.clicked.connect(self._start_download)
        fmt_row.addWidget(self.fmt_combo, 1)
        fmt_row.addWidget(self.btn_download)
        dl.addLayout(fmt_row)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setValue(0)
        dl.addWidget(self.prog)

        self.lbl_status = QLabel("Ready to download media into your project bin and device files.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color: #8A909E; font-size: 11px;")
        dl.addWidget(self.lbl_status)

        lay.addWidget(dl_card)
        if not WEBENGINE_AVAILABLE:
            lay.addStretch()

    def _refresh_bookmarks(self):
        self.bm_list.clear()
        for bm in self.bookmarks:
            it = QListWidgetItem(f"{bm['name']}  —  {bm['url']}")
            it.setData(Qt.UserRole, bm["url"])
            self.bm_list.addItem(it)

    def _on_bookmark_clicked(self, item: QListWidgetItem):
        url = item.data(Qt.UserRole) or ""
        self.url_edit.setText(url)
        self._navigate_url()

    def _navigate_url(self):
        url = self.url_edit.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            self.url_edit.setText(url)
        if self.web_view is not None:
            self.web_view.setUrl(QUrl(url))
        else:
            QDesktopServices.openUrl(QUrl(url))

    def _open_external(self):
        url = self.url_edit.text().strip()
        if url:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            QDesktopServices.openUrl(QUrl(url))

    def _paste_clipboard_url(self):
        txt = QApplication.clipboard().text().strip()
        if txt:
            self.url_edit.setText(txt)

    def _add_bookmark(self):
        url = self.url_edit.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        name, ok = QInputDialog.getText(self, "Save Website Link", "Site Name:", text=urllib.parse.urlparse(url).netloc or "Link")
        if ok and name.strip():
            self.bookmarks.append({"name": name.strip(), "url": url})
            save_bookmarks(self.bookmarks)
            self._refresh_bookmarks()

    def _remove_bookmark(self):
        row = self.bm_list.currentRow()
        if 0 <= row < len(self.bookmarks):
            self.bookmarks.pop(row)
            save_bookmarks(self.bookmarks)
            self._refresh_bookmarks()

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Choose Downloads Folder", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)
            self.settings.data["downloads_dir"] = d
            self.settings.save()

    def _install_ytdlp(self):
        from ai_engine import PackageInstallWorker, resolve_pinned_packages
        if self._pkg_worker and self._pkg_worker.isRunning():
            return
        pinned = resolve_pinned_packages(["yt-dlp"])
        reply = QMessageBox.question(
            self,
            "Install yt-dlp?",
            f"SliCut will run pip inside its Python environment to install:\n\n"
            f"  pip install --upgrade {' '.join(pinned)}\n\n"
            f"This downloads yt-dlp from PyPI over the internet. Continue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self.btn_install_ytdlp.setEnabled(False)
        self.lbl_status.setText(f"Installing {', '.join(pinned)} into SliCut environment...")
        self._pkg_worker = PackageInstallWorker(pinned, "yt-dlp")
        self._pkg_worker.finished_ok.connect(self._on_ytdlp_installed)
        self._pkg_worker.failed.connect(self._on_ytdlp_failed)
        self._pkg_worker.start()

    def _on_ytdlp_installed(self, msg: str):
        self.lbl_status.setText(msg)
        self.btn_install_ytdlp.setVisible(not has_ytdlp())
        self.btn_install_ytdlp.setEnabled(True)

    def _on_ytdlp_failed(self, err: str):
        self.lbl_status.setText(err)
        self.btn_install_ytdlp.setEnabled(True)

    def _start_download(self):
        if self._dl_worker and self._dl_worker.isRunning():
            self._dl_worker.cancel()
            return
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.information(self, "Enter URL", "Paste or type a website or media link in the URL bar first.")
            return
        out_dir = self.dir_edit.text().strip() or CONFIG["DOWNLOADS_DIR"]
        self.settings.data["downloads_dir"] = out_dir
        self.settings.save()

        mode = self.fmt_combo.currentData() or "auto"
        self.prog.setValue(0)
        self.btn_download.setText("Cancel")
        self._dl_worker = MediaDownloadWorker(url, out_dir, mode=mode)
        self._dl_worker.progress.connect(self.prog.setValue)
        self._dl_worker.status_text.connect(self.lbl_status.setText)
        self._dl_worker.finished_file.connect(self._on_dl_done)
        self._dl_worker.failed.connect(self._on_dl_fail)
        self._dl_worker.start()

    def _on_dl_done(self, filepath: str):
        self.btn_download.setText("Download to Bin & Device")
        self.lbl_status.setText(f"Saved & Imported: {Path(filepath).name}")
        self.media_downloaded.emit(filepath)

    def _on_dl_fail(self, err: str):
        self.btn_download.setText("Download to Bin & Device")
        self.lbl_status.setText("Download stopped.")
        QMessageBox.warning(self, "Media Downloader", err)


class UrlDownloadDialog(QDialog):
    """Compact Media Bin URL Downloader Dialog (replaces the cramped embedded browser tab).
    Auto-reads URLs from clipboard, keeps one-click yt-dlp installation, and saves straight
    to both the user's device folder and the SliCut Media Bin."""
    media_downloaded = Signal(str)

    def __init__(self, settings_mgr, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self._dl_worker = None
        self._pkg_worker = None
        self.setWindowTitle("SliCut — Download Media from URL")
        self.resize(520, 270)
        self._build_ui()
        self._autofill_clipboard()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        t = QLabel("Download Video, Audio, or Image from URL")
        t.setStyleSheet("font-weight: 700; font-size: 14px;")
        self.btn_install_ytdlp = QPushButton("Install yt-dlp")
        self.btn_install_ytdlp.setObjectName("PillBtn")
        self.btn_install_ytdlp.setVisible(not has_ytdlp())
        self.btn_install_ytdlp.clicked.connect(self._install_ytdlp)
        hdr.addWidget(t, 1)
        hdr.addWidget(self.btn_install_ytdlp)
        lay.addLayout(hdr)

        if not self.settings.data.get("web_tos_notice_dismissed", False):
            self.tos_banner = QFrame()
            self.tos_banner.setObjectName("SubCard")
            tl = QHBoxLayout(self.tos_banner)
            tl.setContentsMargins(8, 6, 8, 6)
            lbl_tos = QLabel("Note: Downloading from streaming sites may violate their Terms of Service. Use only with media you have rights to download.")
            lbl_tos.setWordWrap(True)
            lbl_tos.setStyleSheet("color: #F59E0B; font-size: 11px;")
            btn_ok_tos = QPushButton("Got it")
            btn_ok_tos.setObjectName("PillBtn")
            btn_ok_tos.clicked.connect(self._dismiss_tos_notice)
            tl.addWidget(lbl_tos, 1)
            tl.addWidget(btn_ok_tos)
            lay.addWidget(self.tos_banner)

        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("Paste YouTube, Pixabay, Pexels, or direct .mp4/.mp3/.png link...")
        self.url_edit.returnPressed.connect(self._start_download)
        btn_paste = QPushButton("Paste")
        btn_paste.clicked.connect(self._paste_clipboard)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(btn_paste)
        lay.addLayout(url_row)

        dir_row = QHBoxLayout()
        default_dir = self.settings.data.get("downloads_dir", CONFIG["DOWNLOADS_DIR"])
        self.dir_edit = QLineEdit(default_dir)
        btn_dir = QPushButton("Folder...")
        btn_dir.clicked.connect(self._browse_dir)
        dir_row.addWidget(QLabel("Save to:"))
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_dir)
        lay.addLayout(dir_row)

        fmt_row = QHBoxLayout()
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItem("Best Video (MP4)", "auto")
        self.fmt_combo.addItem("Audio Only (MP3)", "audio")
        self.fmt_combo.addItem("Direct File / Image", "direct")
        self.btn_download = QPushButton("Download to Bin & Device")
        self.btn_download.setObjectName("PrimaryBtn")
        self.btn_download.clicked.connect(self._start_download)
        fmt_row.addWidget(self.fmt_combo, 1)
        fmt_row.addWidget(self.btn_download)
        lay.addLayout(fmt_row)

        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setValue(0)
        lay.addWidget(self.prog)

        self.lbl_status = QLabel("Files save to your folder and import straight into the Project Bin.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color: #8A909E; font-size: 11px;")
        lay.addWidget(self.lbl_status)

    def _dismiss_tos_notice(self):
        self.settings.data["web_tos_notice_dismissed"] = True
        self.settings.save()
        if hasattr(self, "tos_banner"):
            self.tos_banner.setVisible(False)

    def _autofill_clipboard(self):
        txt = (QApplication.clipboard().text() or "").strip()
        if txt.startswith(("http://", "https://")) and len(txt) < 500:
            self.url_edit.setText(txt)

    def _paste_clipboard(self):
        txt = (QApplication.clipboard().text() or "").strip()
        if txt:
            self.url_edit.setText(txt)

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Choose Downloads Folder", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)
            self.settings.data["downloads_dir"] = d
            self.settings.save()

    def _install_ytdlp(self):
        from ai_engine import PackageInstallWorker, resolve_pinned_packages
        if self._pkg_worker and self._pkg_worker.isRunning():
            return
        pinned = resolve_pinned_packages(["yt-dlp"])
        reply = QMessageBox.question(
            self,
            "Install yt-dlp?",
            f"SliCut will run pip inside its Python environment to install:\n\n"
            f"  pip install --upgrade {' '.join(pinned)}\n\n"
            f"This downloads yt-dlp from PyPI over the internet. Continue?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        self.btn_install_ytdlp.setEnabled(False)
        self.lbl_status.setText(f"Installing {', '.join(pinned)} into SliCut environment...")
        self._pkg_worker = PackageInstallWorker(pinned, "yt-dlp")
        self._pkg_worker.finished_ok.connect(self._on_ytdlp_ok)
        self._pkg_worker.failed.connect(self._on_ytdlp_fail)
        self._pkg_worker.start()

    def _on_ytdlp_ok(self, msg: str):
        self.lbl_status.setText(msg)
        self.btn_install_ytdlp.setVisible(not has_ytdlp())
        self.btn_install_ytdlp.setEnabled(True)

    def _on_ytdlp_fail(self, err: str):
        self.lbl_status.setText(err)
        self.btn_install_ytdlp.setEnabled(True)

    def _start_download(self):
        if self._dl_worker and self._dl_worker.isRunning():
            self._dl_worker.cancel()
            return
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.information(self, "Enter URL", "Paste a website or media URL first.")
            return
        out_dir = self.dir_edit.text().strip() or CONFIG["DOWNLOADS_DIR"]
        self.settings.data["downloads_dir"] = out_dir
        self.settings.save()

        mode = self.fmt_combo.currentData() or "auto"
        self.prog.setValue(0)
        self.btn_download.setText("Cancel")
        self._dl_worker = MediaDownloadWorker(url, out_dir, mode=mode)
        self._dl_worker.progress.connect(self.prog.setValue)
        self._dl_worker.status_text.connect(self.lbl_status.setText)
        self._dl_worker.finished_file.connect(self._on_done)
        self._dl_worker.failed.connect(self._on_fail)
        self._dl_worker.start()

    def _on_done(self, filepath: str):
        self.btn_download.setText("Download to Bin & Device")
        self.lbl_status.setText(f"Saved & Imported: {Path(filepath).name}")
        self.media_downloaded.emit(filepath)

    def _on_fail(self, err: str):
        self.btn_download.setText("Download to Bin & Device")
        self.lbl_status.setText("Download stopped.")
        QMessageBox.warning(self, "URL Downloader", err)

    def closeEvent(self, event):
        if self._dl_worker and self._dl_worker.isRunning():
            self._dl_worker.cancel()
        super().closeEvent(event)
