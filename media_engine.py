# slicut/media_engine.py
import array
import hashlib
import json
import locale
import os
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from PySide6.QtCore import Qt, QMetaObject, QObject, QThread, Signal
from PySide6.QtGui import QImage, QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from config import CONFIG, PLAYBACK_CONFIG
from logger import get_logger

_log = get_logger("slicut.media_engine")

MEDIA_CONFIG = {
    "FFMPEG_BIN": "ffmpeg",
    "FFPROBE_BIN": "ffprobe",
    "WAVEFORM_FAST_SR": 1000,   # Fast 1kHz extraction for 30+ min files
    "MAX_WAVEFORM_PEAKS": 4000, # Caps peak array size for instant timeline painting
    "PREVIEW_FRAME_WIDTH": 960, # Crisp software preview instead of blurry 540p
    "THUMB_WIDTH": 160,
}

AUDIO_ONLY_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma"}


def is_audio_only_extension(filepath: str) -> bool:
    if not filepath:
        return False
    return Path(filepath).suffix.lower() in AUDIO_ONLY_EXTS

_FRAME_CACHE: OrderedDict[tuple[str, int, int], QImage] = OrderedDict()
_TRANS_FRAME_CACHE: OrderedDict[tuple[str, int], QImage] = OrderedDict()
_THUMB_CACHE: OrderedDict[tuple, QImage] = OrderedDict()
_THUMB_LATEST_KEY: OrderedDict[str, tuple] = OrderedDict()
_WAVEFORM_CACHE: OrderedDict[tuple, list[float]] = OrderedDict()

_MAX_CACHE = 120
_MAX_TRANS_CACHE = 64
_MAX_THUMB_CACHE = 256
_MAX_WAVEFORM_CACHE = 128
_CACHE_LOCK = threading.RLock()


def _file_sig(filepath: str) -> tuple:
    try:
        p = Path(filepath)
        st = p.stat()
        return (str(p.resolve()), st.st_size, st.st_mtime_ns)
    except OSError:
        return (str(filepath), 0, 0)


def _put_thumb_cache(filepath: str, sig: tuple, img: QImage):
    """Stores a thumbnail with bounded LRU eviction and synchronized latest-key lookup."""
    with _CACHE_LOCK:
        _THUMB_CACHE[sig] = img
        _THUMB_CACHE.move_to_end(sig)
        _THUMB_LATEST_KEY[filepath] = sig
        _THUMB_LATEST_KEY.move_to_end(filepath)
        while len(_THUMB_CACHE) > _MAX_THUMB_CACHE:
            old_sig, _ = _THUMB_CACHE.popitem(last=False)
            stale_fps = [fp for fp, s in _THUMB_LATEST_KEY.items() if s == old_sig]
            for fp in stale_fps:
                _THUMB_LATEST_KEY.pop(fp, None)
        while len(_THUMB_LATEST_KEY) > _MAX_THUMB_CACHE:
            _THUMB_LATEST_KEY.popitem(last=False)


def _put_waveform_cache(sig: tuple, peaks: list[float]):
    """Stores waveform peaks with bounded LRU eviction."""
    with _CACHE_LOCK:
        _WAVEFORM_CACHE[sig] = peaks
        _WAVEFORM_CACHE.move_to_end(sig)
        while len(_WAVEFORM_CACHE) > _MAX_WAVEFORM_CACHE:
            _WAVEFORM_CACHE.popitem(last=False)

try:
    import mpv
    MPV_AVAILABLE = True
except Exception as exc:
    _log.info("libmpv not loaded (%s); using FFmpeg fallback.", exc)
    mpv = None
    MPV_AVAILABLE = False


try:
    import av as _pyav
    PYAV_AVAILABLE = True
except Exception as _pyav_exc:
    _log.debug("PyAV not loaded (%s); using persistent FFmpeg pipe decoder.", _pyav_exc)
    _pyav = None
    PYAV_AVAILABLE = False


def is_mpv_available() -> bool:
    return MPV_AVAILABLE


def _waveform_cache_file(filepath: str) -> Path | None:
    try:
        p = Path(filepath)
        st = p.stat()
        sig = f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}"
        h = hashlib.md5(sig.encode("utf-8", errors="ignore")).hexdigest()
        cdir = Path(CONFIG["GENERATED_DIR"]) / "wf_cache"
        cdir.mkdir(parents=True, exist_ok=True)
        return cdir / f"{h}.json"
    except Exception:
        return None


def get_cached_waveform(filepath: str) -> list[float] | None:
    """Instant non-blocking lookup from RAM or disk cache (invalidates automatically if file changes)."""
    if not filepath:
        return []
    sig = _file_sig(filepath)
    with _CACHE_LOCK:
        if sig in _WAVEFORM_CACHE:
            _WAVEFORM_CACHE.move_to_end(sig)
            return list(_WAVEFORM_CACHE[sig])
    cf = _waveform_cache_file(filepath)
    if cf and cf.exists():
        try:
            peaks = json.loads(cf.read_text(encoding="utf-8"))
            if isinstance(peaks, list):
                _put_waveform_cache(sig, peaks)
                return list(peaks)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            _log.debug("Ignoring unreadable waveform cache %s: %s", cf, exc)
    return None


def _parse_ffprobe_rate(rate_str: str | None) -> float:
    """Parses an ffprobe rational frame rate like '30000/1001' or '60/1' into float FPS."""
    if not rate_str:
        return 0.0
    s = str(rate_str).strip()
    try:
        if "/" in s:
            num_s, den_s = s.split("/", 1)
            num, den = float(num_s), float(den_s)
            return (num / den) if den > 0.0 else 0.0
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def detect_vfr_from_stream(stream: dict | None, threshold: float = 0.03) -> tuple[bool, float, float]:
    """Detects Variable Frame Rate (VFR) by comparing ffprobe avg_frame_rate vs r_frame_rate.
    Returns (is_vfr, avg_fps, r_fps). A >3% divergence flags VFR without false-positiving on 29.97/30."""
    if not isinstance(stream, dict):
        return False, 0.0, 0.0
    avg_fps = _parse_ffprobe_rate(stream.get("avg_frame_rate"))
    r_fps = _parse_ffprobe_rate(stream.get("r_frame_rate"))
    if avg_fps > 0.1 and r_fps > 0.1:
        diff_ratio = abs(r_fps - avg_fps) / max(r_fps, avg_fps)
        return (diff_ratio > float(threshold)), round(avg_fps, 2), round(r_fps, 2)
    eff = round(avg_fps or r_fps, 2)
    return False, eff, eff


def format_vfr_warning(meta: dict) -> str:
    if not meta or not meta.get("is_vfr"):
        return ""
    return (
        f"VFR Warning: '{meta.get('name', 'clip')}' is Variable Frame Rate "
        f"({meta.get('avg_fps', 0)} vs {meta.get('r_fps', 0)} fps) — enable Proxy or convert to CFR if audio drifts."
    )


def probe_media(filepath: str) -> dict:
    p = Path(filepath)
    if not p.exists() or not p.is_file():
        return {
            "valid": False,
            "error": f"File not found: {filepath}",
            "name": p.name,
            "path": filepath,
            "duration": 0.0,
            "media_type": "invalid",
            "has_audio": False,
            "width": 0,
            "height": 0,
        }
    ext = p.suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        img = QImage(filepath)
        if img.isNull():
            return {
                "valid": False,
                "error": f"Unreadable image file: {p.name}",
                "name": p.name,
                "path": filepath,
                "duration": 0.0,
                "media_type": "invalid",
                "has_audio": False,
                "width": 0,
                "height": 0,
            }
        return {
            "valid": True,
            "name": p.name,
            "path": filepath,
            "duration": 5.0,
            "media_type": "image",
            "has_audio": False,
            "width": img.width(),
            "height": img.height(),
        }

    cmd = [
        MEDIA_CONFIG["FFPROBE_BIN"],
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        filepath,
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except Exception as exc:
        _log.warning("ffprobe failed for %s: %s", filepath, exc)
        return {
            "valid": False,
            "error": f"ffprobe failed: {exc}",
            "name": p.name,
            "path": filepath,
            "duration": 0.0,
            "media_type": "invalid",
            "has_audio": False,
            "width": 0,
            "height": 0,
        }

    if result.returncode != 0 or not result.stdout.strip():
        return {
            "valid": False,
            "error": (result.stderr.strip() or f"Unsupported or corrupted media: {p.name}"),
            "name": p.name,
            "path": filepath,
            "duration": 0.0,
            "media_type": "invalid",
            "has_audio": False,
            "width": 0,
            "height": 0,
        }

    try:
        info = json.loads(result.stdout)
    except Exception as exc:
        return {
            "valid": False,
            "error": f"Invalid ffprobe output: {exc}",
            "name": p.name,
            "path": filepath,
            "duration": 0.0,
            "media_type": "invalid",
            "has_audio": False,
            "width": 0,
            "height": 0,
        }

    streams = info.get("streams", [])
    is_audio_ext = ext in AUDIO_ONLY_EXTS
    real_video_streams = [
        s for s in streams
        if s.get("codec_type") == "video"
        and not int((s.get("disposition") or {}).get("attached_pic", 0) or 0)
    ]
    has_video = (not is_audio_ext) and bool(real_video_streams)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if not has_video and not has_audio:
        return {
            "valid": False,
            "error": f"No video or audio streams found in {p.name}",
            "name": p.name,
            "path": filepath,
            "duration": 0.0,
            "media_type": "invalid",
            "has_audio": False,
            "width": 0,
            "height": 0,
        }

    try:
        duration = float(info.get("format", {}).get("duration", 0.0))
    except Exception:
        duration = 0.0
    if duration <= 0.0:
        for s in streams:
            try:
                sd = float(s.get("duration", 0.0))
                if sd > duration:
                    duration = sd
            except (TypeError, ValueError) as exc:
                _log.debug("Skipping non-numeric stream duration in %s: %s", filepath, exc)

    width, height = 1920, 1080
    is_vfr, avg_fps, r_fps = False, 0.0, 0.0
    for s in real_video_streams:
        width = int(s.get("width", 1920))
        height = int(s.get("height", 1080))
        rot = 0
        try:
            rot = int(round(float((s.get("tags") or {}).get("rotate", 0) or 0)))
        except (TypeError, ValueError):
            rot = 0
        if rot == 0:
            for sd in (s.get("side_data_list") or []):
                if isinstance(sd, dict) and sd.get("rotation") is not None:
                    try:
                        rot = int(round(float(sd.get("rotation"))))
                        break
                    except (TypeError, ValueError):
                        continue
        if abs(rot) % 180 == 90:
            width, height = height, width
        is_vfr, avg_fps, r_fps = detect_vfr_from_stream(s)
        break

    return {
        "valid": True,
        "name": p.name,
        "path": filepath,
        "duration": max(0.2, duration if duration > 0 else 5.0),
        "media_type": "video" if has_video else "audio",
        "has_audio": has_audio,
        "width": width,
        "height": height,
        "is_vfr": is_vfr,
        "avg_fps": avg_fps,
        "r_fps": r_fps,
    }


def extract_thumbnail(filepath: str) -> QImage | None:
    if not filepath:
        return None
    sig = _file_sig(filepath)
    with _CACHE_LOCK:
        if sig in _THUMB_CACHE:
            _THUMB_CACHE.move_to_end(sig)
            return _THUMB_CACHE[sig]
    ext = Path(filepath).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        img = QImage(filepath)
        if not img.isNull():
            thumb = img.scaled(MEDIA_CONFIG["THUMB_WIDTH"], 90, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            _put_thumb_cache(filepath, sig, thumb)
            return thumb
        return None

    cmd = [
        MEDIA_CONFIG["FFMPEG_BIN"],
        "-v", "error",
        "-ss", "0.5",
        "-i", filepath,
        "-vframes", "1",
        "-vf", f"scale={MEDIA_CONFIG['THUMB_WIDTH']}:-2",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15)
        if proc.returncode != 0 or not proc.stdout:
            return None
        img = QImage.fromData(proc.stdout, "PNG")
        if img.isNull():
            return None
        _put_thumb_cache(filepath, sig, img)
        return img
    except Exception as exc:
        _log.warning("Thumbnail extract failed for %s: %s", filepath, exc)
        return None


def get_cached_thumbnail(filepath: str) -> QImage | None:
    if not filepath:
        return None
    with _CACHE_LOCK:
        sig = _THUMB_LATEST_KEY.get(filepath)
        if sig is not None and sig in _THUMB_CACHE:
            _THUMB_CACHE.move_to_end(sig)
            _THUMB_LATEST_KEY.move_to_end(filepath)
            return _THUMB_CACHE[sig]
    return None


def extract_waveform_peaks(filepath: str) -> list[float]:
    """Fast 1kHz waveform extractor with RAM + disk cache so saved projects load in < 1 second."""
    cached = get_cached_waveform(filepath)
    if cached is not None:
        return cached

    sr = MEDIA_CONFIG["WAVEFORM_FAST_SR"]
    cmd = [
        MEDIA_CONFIG["FFMPEG_BIN"],
        "-v", "error",
        "-i", filepath,
        "-vn",
        "-ac", "1",
        "-ar", str(sr),
        "-f", "s16le",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=45)
    except Exception as exc:
        _log.warning("Waveform extract failed for %s: %s", filepath, exc)
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []

    samples = array.array("h")
    samples.frombytes(proc.stdout[: len(proc.stdout) - (len(proc.stdout) % 2)])
    if not samples:
        return []

    total = len(samples)
    max_peaks = MEDIA_CONFIG["MAX_WAVEFORM_PEAKS"]
    chunk_size = max(25, total // max_peaks) if total > max_peaks * 25 else 25

    peaks = []
    for i in range(0, total, chunk_size):
        window = samples[i : i + chunk_size]
        max_val = max(abs(min(window)), abs(max(window)))
        peaks.append(round(min(1.0, max_val / 32768.0), 3))

    _put_waveform_cache(_file_sig(filepath), peaks)
    cf = _waveform_cache_file(filepath)
    if cf:
        try:
            cf.write_text(json.dumps(peaks), encoding="utf-8")
        except OSError as exc:
            _log.debug("Could not persist waveform cache %s: %s", cf, exc)
    return list(peaks)


class WaveformBatchWorker(QThread):
    """Background worker that extracts waveforms + thumbnails for unique project files without blocking UI."""
    waveform_ready = Signal(str, list)
    thumb_ready = Signal(str)

    def __init__(self, filepaths: list[str], thumb_paths: list[str] | None = None):
        super().__init__()
        self.filepaths = list(dict.fromkeys([fp for fp in filepaths if fp and Path(fp).exists()]))
        self.thumb_paths = list(dict.fromkeys([fp for fp in (thumb_paths or []) if fp and Path(fp).exists()]))
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        for fp in self.thumb_paths:
            if self._stop:
                return
            with _CACHE_LOCK:
                has_thumb = _file_sig(fp) in _THUMB_CACHE
            if not has_thumb:
                extract_thumbnail(fp)
                self.thumb_ready.emit(fp)
        for fp in self.filepaths:
            if self._stop:
                return
            peaks = extract_waveform_peaks(fp)
            if peaks:
                self.waveform_ready.emit(fp, peaks)


class _PyAvStreamReader:
    """In-process multi-threaded PyAV decoder for smooth software preview."""
    def __init__(self, filepath: str, width: int):
        self.filepath = filepath
        self.width = max(64, int(width))
        self.container = _pyav.open(filepath)
        self.stream = next((s for s in self.container.streams if s.type == "video"), None)
        if self.stream is None:
            self.container.close()
            raise RuntimeError("No video stream found")
        self.stream.thread_type = "AUTO"
        self._iter = None
        self._last_pts_sec = -1e9
        self._last_img: QImage | None = None
        self.target_h = self._compute_target_h()

    def _compute_target_h(self) -> int:
        cc = self.stream.codec_context
        sw = max(2, int(cc.width or 1920))
        sh = max(2, int(cc.height or 1080))
        sar = self.stream.sample_aspect_ratio
        if sar and sar.numerator and sar.denominator and sar.numerator != sar.denominator:
            sw = max(2, int(round(sw * (float(sar.numerator) / float(sar.denominator)))))
        rot = 0
        try:
            rot = int(round(float((self.stream.metadata or {}).get("rotate", 0) or 0)))
        except (TypeError, ValueError):
            rot = 0
        if abs(rot) % 180 == 90:
            sw, sh = sh, sw
        th = max(2, int(round(self.width * (sh / float(sw)))))
        return th - (th % 2)

    def _frame_to_qimage(self, frame) -> QImage:
        rgb = frame.reformat(width=self.width, height=self.target_h, format="rgb24")
        arr = rgb.to_ndarray()
        h, w, _ = arr.shape
        return QImage(arr.data, w, h, w * 3, QImage.Format_RGB888).copy()

    def decode_at(self, time_sec: float) -> QImage | None:
        t = max(0.0, float(time_sec))
        tb = float(self.stream.time_base) if self.stream.time_base else (1.0 / 1000.0)
        need_seek = (self._iter is None) or (t < self._last_pts_sec - 0.04) or (t > self._last_pts_sec + 1.5)
        if need_seek:
            try:
                self.container.seek(int(t * 1_000_000), any_frame=False, backward=True)
            except Exception as exc:
                _log.debug("PyAV seek note (%s): %s", self.filepath, exc)
            self._iter = self.container.decode(self.stream)
            self._last_pts_sec = -1e9

        best = self._last_img
        for frame in self._iter:
            pts_sec = float(frame.pts * tb) if frame.pts is not None else t
            self._last_pts_sec = pts_sec
            best = self._frame_to_qimage(frame)
            self._last_img = best
            if pts_sec >= t - 0.015:
                break
        return best

    def close(self):
        try:
            self.container.close()
        except Exception as exc:
            _log.debug("PyAV container close note: %s", exc)


class _PersistentFfmpegPipe:
    """Persistent raw-RGB24 FFmpeg pipe for smooth sequential preview without spawning per-frame PNGs."""
    FPS = 24

    def __init__(self, filepath: str, width: int):
        self.filepath = filepath
        self.width = max(64, int(width) - (int(width) % 2))
        meta = probe_media(filepath)
        sw = max(2, int(meta.get("width", 1920) or 1920))
        sh = max(2, int(meta.get("height", 1080) or 1080))
        th = max(2, int(round(self.width * (sh / float(sw)))))
        self.height = th - (th % 2)
        self.frame_bytes = self.width * self.height * 3
        self._proc = None
        self._start_sec = 0.0
        self._next_idx = 0
        self._last_img: QImage | None = None

    def _start(self, seek_sec: float):
        self.close()
        self._start_sec = max(0.0, float(seek_sec))
        self._next_idx = 0
        cmd = [
            MEDIA_CONFIG["FFMPEG_BIN"],
            "-v", "error",
            "-threads", "0",
            "-ss", f"{self._start_sec:.3f}",
            "-i", self.filepath,
            "-an",
            "-vf", f"fps={self.FPS},scale='trunc(iw*sar/2)*2':ih,scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
            "-f", "rawvideo",
            "-pix_fmt", "rgb24",
            "-",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=self.frame_bytes,
            )
        except Exception as exc:
            _log.debug("Persistent pipe start failed (%s): %s", self.filepath, exc)
            self._proc = None

    def decode_at(self, time_sec: float) -> QImage | None:
        t = max(0.0, float(time_sec))
        rel = t - self._start_sec
        target_idx = int(round(rel * self.FPS))
        if self._proc is None or rel < -0.05 or target_idx < self._next_idx - 1 or target_idx > self._next_idx + self.FPS * 2:
            self._start(t)
            target_idx = 0
        if self._proc is None or self._proc.stdout is None:
            return self._last_img
        while self._next_idx <= target_idx:
            raw = self._proc.stdout.read(self.frame_bytes)
            if not raw or len(raw) < self.frame_bytes:
                self.close()
                break
            self._last_img = QImage(raw, self.width, self.height, self.width * 3, QImage.Format_RGB888).copy()
            self._next_idx += 1
        return self._last_img

    def close(self):
        if self._proc is not None:
            try:
                if self._proc.stdout:
                    self._proc.stdout.close()
            except OSError as exc:
                _log.debug("Preview pipe stdout close note: %s", exc)
            try:
                self._proc.terminate()
                self._proc.wait(timeout=0.5)
            except Exception as exc:
                _log.debug("Preview pipe terminate note: %s", exc)
                try:
                    self._proc.kill()
                except OSError as kill_exc:
                    _log.debug("Preview pipe kill note: %s", kill_exc)
            self._proc = None


class _FastStreamDecoderPool:
    """Thread-safe LRU pool of persistent video decoders (PyAV preferred, raw FFmpeg pipe fallback)."""
    MAX_READERS = 4

    def __init__(self):
        self._lock = threading.Lock()
        self._readers: OrderedDict[tuple[str, int], object] = OrderedDict()

    def decode(self, filepath: str, time_sec: float, width: int) -> QImage | None:
        w = max(64, int(width) - (int(width) % 2))
        key = (filepath, w)
        with self._lock:
            reader = self._readers.get(key)
            if reader is not None:
                self._readers.move_to_end(key)
            else:
                while len(self._readers) >= self.MAX_READERS:
                    _, old = self._readers.popitem(last=False)
                    old.close()
                if PYAV_AVAILABLE:
                    try:
                        reader = _PyAvStreamReader(filepath, w)
                    except Exception as exc:
                        _log.debug("PyAV open failed for %s (%s); using pipe.", filepath, exc)
                        reader = _PersistentFfmpegPipe(filepath, w)
                else:
                    reader = _PersistentFfmpegPipe(filepath, w)
                self._readers[key] = reader
            try:
                img = reader.decode_at(time_sec)
                if img is not None and not img.isNull():
                    return img
            except Exception as exc:
                _log.debug("Stream reader decode error (%s): %s", filepath, exc)
                old = self._readers.pop(key, None)
                if old is not None:
                    old.close()
        return _decode_frame_ffmpeg_oneshot(filepath, time_sec, w)

    def shutdown(self):
        with self._lock:
            for reader in self._readers.values():
                reader.close()
            self._readers.clear()


_FAST_DECODER = _FastStreamDecoderPool()


def _decode_frame_ffmpeg_oneshot(filepath: str, time_sec: float, width: int) -> QImage | None:
    cmd = [
        MEDIA_CONFIG["FFMPEG_BIN"],
        "-v", "error",
        "-ss", f"{max(0.0, time_sec):.3f}",
        "-i", filepath,
        "-vframes", "1",
        "-vf", f"scale='trunc(iw*sar/2)*2':ih,scale={width}:-2,setsar=1",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=8)
        if proc.returncode != 0 or not proc.stdout:
            return None
        img = QImage.fromData(proc.stdout, "PNG")
        return None if img.isNull() else img
    except Exception as exc:
        _log.warning("Frame decode failed (%s @ %.2fs): %s", filepath, time_sec, exc)
        return None


def _decode_frame_ffmpeg(filepath: str, time_sec: float, width: int) -> QImage | None:
    return _FAST_DECODER.decode(filepath, time_sec, width)


class AsyncFrameDecoder(QObject):
    """Background per-file latest-wins frame fetcher so PiP & joined transitions never starve each other."""
    frame_ready = Signal()

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._pending_map: OrderedDict[tuple[str, bool], tuple[str, float, int, bool]] = OrderedDict()
        self._running = True
        self._event = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def request(self, filepath: str, time_sec: float, width: int = 960, is_trans: bool = False):
        req_key = (filepath, bool(is_trans))
        with self._lock:
            self._pending_map[req_key] = (filepath, time_sec, width, is_trans)
            self._pending_map.move_to_end(req_key)
            while len(self._pending_map) > 6:
                self._pending_map.popitem(last=False)
        self._event.set()

    def _loop(self):
        while self._running:
            self._event.wait(0.25)
            while self._running:
                with self._lock:
                    if not self._pending_map:
                        self._event.clear()
                        break
                    _, req = self._pending_map.popitem(last=False)
                fp, t_sec, width, is_trans = req
                img = _decode_frame_ffmpeg(fp, t_sec, width)
                if img is None:
                    continue
                with _CACHE_LOCK:
                    if is_trans:
                        key = (fp, max(0, int(round(t_sec * 15.0))))
                        _TRANS_FRAME_CACHE[key] = img
                        if len(_TRANS_FRAME_CACHE) > _MAX_TRANS_CACHE:
                            _TRANS_FRAME_CACHE.popitem(last=False)
                    else:
                        key = (fp, max(0, int(round(t_sec * 24.0))), int(width))
                        _FRAME_CACHE[key] = img
                        if len(_FRAME_CACHE) > _MAX_CACHE:
                            _FRAME_CACHE.popitem(last=False)
                self.frame_ready.emit()

    def shutdown(self):
        self._running = False
        self._event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.5)
        _FAST_DECODER.shutdown()


ASYNC_DECODER = AsyncFrameDecoder()


def _nearest_cached_frame(cache: OrderedDict, filepath: str, bucket: int, min_width: int = 0) -> QImage | None:
    best_hi = None
    best_hi_dist = 999999
    best_any = None
    best_any_dist = 999999
    for k, img in cache.items():
        if k[0] != filepath:
            continue
        d = abs(k[1] - bucket)
        if d < best_any_dist:
            best_any_dist = d
            best_any = img
        w_k = k[2] if len(k) >= 3 else img.width()
        if w_k >= min_width and d < best_hi_dist:
            best_hi_dist = d
            best_hi = img
    return best_hi if best_hi is not None else best_any


def extract_video_frame(filepath: str, time_sec: float, non_blocking: bool = False, width: int | None = None) -> QImage | None:
    if not filepath:
        return None
    ext = Path(filepath).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        key = (filepath, 0, 0)
        with _CACHE_LOCK:
            if key not in _FRAME_CACHE:
                img = QImage(filepath)
                if not img.isNull():
                    _FRAME_CACHE[key] = img
            return _FRAME_CACHE.get(key)

    target_w = int(width) if (width and width > 0) else MEDIA_CONFIG["PREVIEW_FRAME_WIDTH"]
    target_w = max(64, target_w - (target_w % 2))
    bucket = max(0, int(round(time_sec * 24)))
    key = (filepath, bucket, target_w)
    with _CACHE_LOCK:
        if key in _FRAME_CACHE:
            _FRAME_CACHE.move_to_end(key)
            return _FRAME_CACHE[key]
        if non_blocking:
            fallback = _nearest_cached_frame(_FRAME_CACHE, filepath, bucket, min_width=int(target_w * 0.85))
            ASYNC_DECODER.request(filepath, time_sec, target_w, is_trans=False)
            return fallback

    img = _decode_frame_ffmpeg(filepath, time_sec, target_w)
    if img is not None:
        with _CACHE_LOCK:
            _FRAME_CACHE[key] = img
            if len(_FRAME_CACHE) > _MAX_CACHE:
                _FRAME_CACHE.popitem(last=False)
    return img


def get_transition_frame(filepath: str, time_sec: float) -> QImage | None:
    """Non-blocking cached frame for smooth transition playback even on 4K video."""
    if not filepath:
        return None
    ext = Path(filepath).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
        key = (filepath, 0)
        with _CACHE_LOCK:
            if key not in _TRANS_FRAME_CACHE:
                img = QImage(filepath)
                if not img.isNull():
                    if img.width() > 960:
                        img = img.scaledToWidth(960, Qt.SmoothTransformation)
                    _TRANS_FRAME_CACHE[key] = img
            return _TRANS_FRAME_CACHE.get(key)

    bucket = max(0, int(round(time_sec * 15.0)))
    key = (filepath, bucket)
    with _CACHE_LOCK:
        if key in _TRANS_FRAME_CACHE:
            _TRANS_FRAME_CACHE.move_to_end(key)
            return _TRANS_FRAME_CACHE[key]
        fallback = _nearest_cached_frame(_TRANS_FRAME_CACHE, filepath, bucket) or _nearest_cached_frame(_FRAME_CACHE, filepath, int(round(time_sec * 24)), min_width=640)
    ASYNC_DECODER.request(filepath, time_sec, 960, is_trans=True)
    return fallback


class MediaImportWorker(QThread):
    """Background worker to probe media, extract thumbnails & waveforms without freezing UI.
    Isolates per-file failures so one corrupt file never aborts a batch import."""
    item_ready = Signal(dict, object)
    item_failed = Signal(str, str)

    def __init__(self, entries: list[tuple[str, str]], auto_place: bool = False):
        super().__init__()
        self.entries = entries
        self.auto_place = auto_place

    def run(self):
        for fp, folder_path in self.entries:
            try:
                meta = probe_media(fp)
                if not meta.get("valid", True):
                    self.item_failed.emit(fp, meta.get("error", "Invalid or unsupported media file."))
                    continue
                meta["folder"] = folder_path
                meta["auto_place"] = self.auto_place
                thumb = extract_thumbnail(fp) if meta["media_type"] in ("video", "image") else None
                meta["waveform"] = extract_waveform_peaks(fp) if meta["has_audio"] else []
                self.item_ready.emit(meta, thumb)
            except Exception as exc:
                _log.warning("MediaImportWorker skipped %s: %s", fp, exc)
                self.item_failed.emit(fp, str(exc))


def _get_gl_proc_address(_ctx, name: bytes):
    gl_ctx = QOpenGLContext.currentContext()
    if gl_ctx is None:
        return 0
    addr = gl_ctx.getProcAddress(name)
    return int(addr) if addr else 0


AUDIO_RESYNC_THRESHOLD_SEC = 0.45
AUDIO_RESYNC_COOLDOWN_SEC = 1.20


class _AudioSlot:
    """Single lightweight audio-only libmpv player slot with smooth clock readout & anti-chop resync."""
    def __init__(self):
        self.player = None
        self.active_file = None
        self.active_clip_id = None
        self.active_af = ""
        self._last_volume = -1.0
        self._last_speed = -1.0
        self._last_seek_mono = 0.0
        if MPV_AVAILABLE and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            try:
                locale.setlocale(locale.LC_NUMERIC, "C")
                self.player = mpv.MPV(
                    vid="no",
                    keep_open="yes",
                    idle="yes",
                    pause=True,
                    hr_seek="yes",
                    audio_client_name="SliCut",
                )
            except Exception as exc:
                _log.warning("_AudioSlot init failed: %s", exc)
                self.player = None

    def _expected_src_time(self, clip, t_now: float) -> float:
        spd = max(0.25, float(getattr(clip, "speed", 1.0)))
        return max(0.0, float(clip.source_offset) + max(0.0, float(t_now) - float(clip.start_sec)) * spd)

    def get_timeline_pos(self, clip) -> float | None:
        """Returns the current timeline timestamp (sec) reported by PipeWire/libmpv's hardware audio clock."""
        if not self.player or clip is None or self.active_clip_id != clip.clip_id:
            return None
        try:
            if self.player.pause:
                return None
            pos = self.player.time_pos
            if pos is None:
                return None
            spd = max(0.25, float(getattr(clip, "speed", 1.0)))
            return float(clip.start_sec) + (float(pos) - float(clip.source_offset)) / spd
        except Exception:
            return None

    def sync(self, clip, t_now: float, playing: bool, force: bool = False, shuttle_rate: float = 1.0):
        if not self.player:
            return
        if clip is None or not clip.filepath or getattr(clip, "muted", False):
            self.pause()
            self.active_clip_id = None
            return
        from audio_fx import build_mpv_af_chain, evaluate_clip_volume_pct
        try:
            src_t = self._expected_src_time(clip, t_now)
            need_load = (self.active_file != clip.filepath)

            af_str = build_mpv_af_chain(clip)
            if af_str != self.active_af:
                self.active_af = af_str
                try:
                    self.player.af = af_str
                except Exception as exc:
                    _log.warning("mpv af apply failed (%s): %s", af_str, exc)

            spd = max(0.25, min(4.0, float(getattr(clip, "speed", 1.0)) * max(0.25, float(shuttle_rate))))
            if abs(spd - self._last_speed) > 0.005:
                self.player.speed = spd
                self._last_speed = spd

            eff_vol = evaluate_clip_volume_pct(clip, t_now)
            if abs(eff_vol - self._last_volume) > 0.4:
                self.player.volume = eff_vol
                self._last_volume = eff_vol

            if need_load:
                # Set start= BEFORE loadfile so libmpv starts at exact offset without dropping seek
                self.active_file = clip.filepath
                self.player.start = f"{src_t:.3f}"
                self.player.loadfile(clip.filepath, "replace")
                self._last_seek_mono = time.monotonic()
            elif force or self.active_clip_id != clip.clip_id or not playing:
                self.player.start = "none"
                self.player.seek(src_t, reference="absolute+exact")
                self._last_seek_mono = time.monotonic()

            self.active_clip_id = clip.clip_id
            self.player.pause = not playing
        except Exception as exc:
            _log.debug("_AudioSlot sync note: %s", exc)

    def update_live_volume_and_fx(self, clip, t_now: float, shuttle_rate: float = 1.0):
        if not self.player or clip is None:
            return
        from audio_fx import build_mpv_af_chain, evaluate_clip_volume_pct
        try:
            af_str = build_mpv_af_chain(clip)
            if af_str != self.active_af:
                self.active_af = af_str
                self.player.af = af_str
            spd = max(0.25, min(4.0, float(getattr(clip, "speed", 1.0)) * max(0.25, float(shuttle_rate))))
            if abs(spd - self._last_speed) > 0.005:
                self.player.speed = spd
                self._last_speed = spd
            eff_vol = evaluate_clip_volume_pct(clip, t_now)
            if abs(eff_vol - self._last_volume) > 0.4:
                self.player.volume = eff_vol
                self._last_volume = eff_vol

            # Keep playback unpaused; only emergency-resync if drift exceeds 450ms (prevents PipeWire seek chop)
            if self.player.pause:
                self.player.pause = False
            now = time.monotonic()
            if (now - self._last_seek_mono) > AUDIO_RESYNC_COOLDOWN_SEC:
                pos = self.player.time_pos
                if pos is not None:
                    expected = self._expected_src_time(clip, t_now)
                    if abs(float(pos) - expected) > AUDIO_RESYNC_THRESHOLD_SEC:
                        self.player.seek(expected, reference="absolute+exact")
                        self._last_seek_mono = now
        except Exception as exc:
            _log.debug("_AudioSlot live volume note: %s", exc)

    def pause(self):
        if self.player:
            try:
                self.player.pause = True
            except Exception as exc:
                _log.debug("_AudioSlot pause note: %s", exc)

    def shutdown(self):
        if self.player:
            try:
                self.player.terminate()
                self.player = None
            except Exception as exc:
                _log.debug("_AudioSlot shutdown note: %s", exc)


class MpvAudioPlayer:
    """Multi-track audio mixer supporting up to 10 simultaneous audio tracks with exact sync, FX & fades."""
    MAX_TRACKS = 10

    def __init__(self):
        self._slots: dict[str, _AudioSlot] = {}
        self._idle_slots: list[_AudioSlot] = []
        self._active_clip_ids: set[str] = set()
        self._preview_slot: _AudioSlot | None = None

    def _acquire_slot(self, preferred_file: str = "") -> _AudioSlot:
        # Prefer reusing an idle slot that already has the same file loaded (zero reload latency!)
        if preferred_file:
            for i, sl in enumerate(self._idle_slots):
                if sl.active_file == preferred_file:
                    return self._idle_slots.pop(i)
        if self._idle_slots:
            return self._idle_slots.pop()
        return _AudioSlot()

    def sync_clips(self, clips: list, t_now: float, playing: bool, force: bool = False, shuttle_rate: float = 1.0):
        if not MPV_AVAILABLE:
            return
        active_list = [c for c in (clips or []) if c and c.filepath and not getattr(c, "muted", False)][:self.MAX_TRACKS]
        wanted_ids = {c.clip_id for c in active_list}

        for cid in list(self._slots.keys()):
            if cid not in wanted_ids:
                slot = self._slots.pop(cid)
                slot.pause()
                slot.active_clip_id = None
                self._idle_slots.append(slot)

        for c in active_list:
            slot = self._slots.get(c.clip_id)
            is_new = slot is None
            if is_new:
                slot = self._acquire_slot(c.filepath)
                self._slots[c.clip_id] = slot
            slot.sync(c, t_now, playing=playing, force=(force or is_new), shuttle_rate=shuttle_rate)

        self._active_clip_ids = wanted_ids

    def tick_clips(self, clips: list, t_now: float, shuttle_rate: float = 1.0):
        """Called every playback tick: syncs entering/exiting tracks, updates fades, and keeps audio locked in sync."""
        if not MPV_AVAILABLE:
            return
        active_list = [c for c in (clips or []) if c and c.filepath and not getattr(c, "muted", False)][:self.MAX_TRACKS]
        wanted_ids = {c.clip_id for c in active_list}

        if wanted_ids != self._active_clip_ids:
            self.sync_clips(active_list, t_now, playing=True, force=False, shuttle_rate=shuttle_rate)
        else:
            for c in active_list:
                slot = self._slots.get(c.clip_id)
                if slot:
                    slot.update_live_volume_and_fx(c, t_now, shuttle_rate=shuttle_rate)

    def get_master_clock_sec(self, clips: list) -> float | None:
        """Returns the hardware audio clock timeline timestamp from the first active unmuted audio slot."""
        if not MPV_AVAILABLE or not clips:
            return None
        for c in clips:
            if not c or getattr(c, "muted", False):
                continue
            slot = self._slots.get(c.clip_id)
            if slot:
                t_aud = slot.get_timeline_pos(c)
                if t_aud is not None:
                    return t_aud
        return None

    def sync(self, clip, t_now: float, playing: bool, force: bool = False):
        self.sync_clips([clip] if clip else [], t_now, playing=playing, force=force)

    def play_preview_wav(self, wav_path: str):
        if not wav_path or not Path(wav_path).exists():
            return
        if MPV_AVAILABLE:
            if self._preview_slot is None:
                self._preview_slot = _AudioSlot()
            if self._preview_slot.player:
                try:
                    self._preview_slot.player.af = ""
                    self._preview_slot.player.volume = 100
                    self._preview_slot.player.start = "0"
                    self._preview_slot.player.loadfile(wav_path, "replace")
                    self._preview_slot.player.pause = False
                    return
                except Exception as exc:
                    _log.debug("Preview wav mpv note: %s", exc)
        for cmd in (["paplay", wav_path], ["aplay", wav_path], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", wav_path]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except Exception:
                continue

    def pause(self):
        for slot in self._slots.values():
            slot.pause()

    def shutdown(self):
        for slot in self._slots.values():
            slot.shutdown()
        self._slots.clear()
        for slot in self._idle_slots:
            slot.shutdown()
        self._idle_slots.clear()
        if self._preview_slot:
            self._preview_slot.shutdown()
            self._preview_slot = None


class AudioFxPreviewWorker(QThread):
    """Renders a fast 2.8-second processed WAV snippet to audition any Audio FX or clip audio stack."""
    ready_wav = Signal(str)
    failed = Signal(str)

    def __init__(self, src_path: str, start_sec: float, filter_str: str):
        super().__init__()
        self.src_path = src_path
        self.start_sec = max(0.0, float(start_sec))
        self.filter_str = filter_str or "anull"

    def run(self):
        out_dir = Path(CONFIG["GENERATED_DIR"]) / "preview"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_wav = out_dir / f"afx_prev_{int(time.time() * 1000) % 1000000}.wav"

        if self.src_path and Path(self.src_path).exists():
            cmd = [
                MEDIA_CONFIG["FFMPEG_BIN"], "-y", "-v", "error",
                "-ss", f"{self.start_sec:.2f}",
                "-t", "2.8",
                "-i", self.src_path,
                "-vn", "-af", self.filter_str,
                "-ar", "44100", "-ac", "2",
                str(out_wav),
            ]
        else:
            cmd = [
                MEDIA_CONFIG["FFMPEG_BIN"], "-y", "-v", "error",
                "-f", "lavfi",
                "-i", "aevalsrc=0.35*sin(2*PI*220*t)+0.25*sin(2*PI*330*t)+0.2*sin(2*PI*440*t):d=2.2:s=44100",
                "-af", f"afade=t=in:st=0:d=0.1,afade=t=out:st=1.9:d=0.3,{self.filter_str}",
                "-ar", "44100", "-ac", "2",
                str(out_wav),
            ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if proc.returncode == 0 and out_wav.exists():
                self.ready_wav.emit(str(out_wav))
            else:
                self.failed.emit(proc.stderr.strip() or "Could not render audio preview.")
        except Exception as exc:
            self.failed.emit(str(exc))


class MpvGLWidget(QOpenGLWidget):
    """Hardware-accelerated libmpv video surface rendered inside Qt6 QOpenGLWidget (4K-tuned)."""
    mpv_ready = Signal(bool)

    def __init__(self, settings_mgr, parent=None):
        super().__init__(parent)
        self.settings = settings_mgr
        self.player = None
        self.render_ctx = None
        self._active_file = None
        self._active_vf = ""
        self._ready = False
        self._last_seek_ts = 0.0
        self._last_speed = -1.0
        self._last_volume = -1
        self._gl_proc_cb = None

        is_offscreen = os.environ.get("QT_QPA_PLATFORM") == "offscreen"
        if MPV_AVAILABLE and not is_offscreen and self.settings.data.get("playback_backend", "mpv") == "mpv":
            try:
                locale.setlocale(locale.LC_NUMERIC, "C")
                hwdec = self.settings.data.get("mpv_hwdec", PLAYBACK_CONFIG["HWDEC"])
                self.player = mpv.MPV(
                    vo=PLAYBACK_CONFIG["VO"],
                    hwdec=hwdec,
                    hr_seek=PLAYBACK_CONFIG["HR_SEEK"],
                    vd_lavc_fast=True,
                    cache="yes",
                    demuxer_max_bytes="64MiB",
                    demuxer_max_back_bytes="16MiB",
                    keepaspect="yes",
                    video_aspect_override="no",
                    keep_open="yes",
                    idle="yes",
                    osc=False,
                    input_default_bindings=False,
                    input_vo_keyboard=False,
                    pause=True,
                )
            except Exception as exc:
                _log.warning("MpvGLWidget init failed: %s", exc)
                self.player = None

    @property
    def active(self) -> bool:
        return self.player is not None and self.render_ctx is not None

    def initializeGL(self):
        if self.player is None:
            self.mpv_ready.emit(False)
            return
        try:
            self._gl_proc_cb = mpv.MpvGlGetProcAddressFn(_get_gl_proc_address)
            self.render_ctx = mpv.MpvRenderContext(
                self.player,
                "opengl",
                opengl_init_params={"get_proc_address": self._gl_proc_cb},
            )
            self.render_ctx.update_cb = self._on_mpv_update
            self._ready = True
            self.mpv_ready.emit(True)
        except Exception as exc:
            _log.warning("MpvRenderContext init failed: %s", exc)
            self.render_ctx = None
            self._ready = False
            self.mpv_ready.emit(False)

    def _on_mpv_update(self):
        QMetaObject.invokeMethod(self, "update", Qt.QueuedConnection)

    def paintGL(self):
        if not self.render_ctx:
            return
        dpr = self.devicePixelRatioF()
        w = max(1, int(self.width() * dpr))
        h = max(1, int(self.height() * dpr))
        try:
            self.render_ctx.render(
                flip_y=True,
                opengl_fbo={
                    "fbo": int(self.defaultFramebufferObject()),
                    "w": w,
                    "h": h,
                },
            )
        except Exception as exc:
            _log.debug("paintGL render note: %s", exc)

    def set_vf_chain(self, vf_str: str):
        if not self.player or vf_str == self._active_vf:
            return
        self._active_vf = vf_str
        try:
            self.player.vf = vf_str
        except Exception as exc:
            _log.warning("mpv vf apply failed (%s): %s", vf_str, exc)

    def set_playback_speed(self, speed: float):
        if not self.player:
            return
        try:
            self.player.speed = max(0.25, min(4.0, float(speed)))
        except Exception as exc:
            _log.debug("set_playback_speed note: %s", exc)

    def load_and_seek(
        self,
        filepath: str,
        pos_sec: float,
        speed: float = 1.0,
        volume: int = 100,
        muted: bool = False,
        play: bool = False,
        force: bool = False,
        fast_scrub: bool = False,
        vf_chain: str = "",
    ) -> bool:
        if not self.player:
            return False
        now = time.monotonic()
        throttle = PLAYBACK_CONFIG["SCRUB_THROTTLE_MS"] / 1000.0
        if not force and not play and (now - self._last_seek_ts) < throttle and self._active_file == filepath:
            return False
        self._last_seek_ts = now

        try:
            self.set_vf_chain(vf_chain)
            eff_spd = max(0.25, min(4.0, float(speed)))
            if abs(eff_spd - self._last_speed) > 0.005:
                self.player.speed = eff_spd
                self._last_speed = eff_spd
            eff_vol = 0 if muted else max(0, min(200, int(volume)))
            if eff_vol != self._last_volume:
                self.player.volume = eff_vol
                self._last_volume = eff_vol
            target_t = max(0.0, float(pos_sec))
            need_reload = (self._active_file != filepath)
            if not need_reload and play:
                try:
                    if getattr(self.player, "eof_reached", False):
                        force = True
                except Exception as eof_exc:
                    _log.debug("eof_reached check note: %s", eof_exc)

            if need_reload:
                self._active_file = filepath
                self.player.start = f"{target_t:.3f}"
                self.player.loadfile(filepath, "replace")
            else:
                self.player.start = "none"
                try:
                    if fast_scrub and hasattr(self.player, "command_async"):
                        try:
                            self.player.command_async("seek", f"{target_t:.3f}", "absolute+keyframes")
                        except Exception as async_exc:
                            _log.debug("command_async seek fallback: %s", async_exc)
                            self.player.seek(target_t, reference="absolute+keyframes")
                    else:
                        ref = "absolute+keyframes" if fast_scrub else "absolute+exact"
                        self.player.seek(target_t, reference=ref)
                except Exception as seek_exc:
                    _log.debug("mpv seek deferred while loading (%s): %s", filepath, seek_exc)
                    if force:
                        try:
                            self.player.start = f"{target_t:.3f}"
                            self.player.loadfile(filepath, "replace")
                        except Exception as rel_exc:
                            _log.debug("mpv reload fallback note: %s", rel_exc)

            try:
                self.player.pause = not play
            except Exception as pause_exc:
                _log.debug("mpv pause state apply note: %s", pause_exc)
            return True
        except Exception as exc:
            _log.debug("load_and_seek note: %s", exc)
            return False

    def set_paused(self, paused: bool):
        if not self.player:
            return
        try:
            self.player.pause = paused
        except Exception as exc:
            _log.debug("set_paused note: %s", exc)

    def apply_color_grading(self, values: dict):
        if not self.player:
            return
        try:
            self.player.brightness = int(max(-100, min(100, values.get("exposure", 0))))
            self.player.contrast = int(max(-100, min(100, values.get("contrast", 0))))
            self.player.saturation = int(max(-100, min(100, values.get("saturation", 0))))
            self.player.gamma = int(max(-100, min(100, values.get("gamma", 0))))
        except Exception as exc:
            _log.debug("apply_color_grading note: %s", exc)

    def shutdown(self):
        try:
            if self.render_ctx is not None:
                self.makeCurrent()
                self.render_ctx.free()
                self.render_ctx = None
                self.doneCurrent()
        except Exception as exc:
            _log.debug("render_ctx free note: %s", exc)
        try:
            if self.player is not None:
                self.player.terminate()
                self.player = None
        except Exception as exc:
            _log.debug("mpv terminate note: %s", exc)
