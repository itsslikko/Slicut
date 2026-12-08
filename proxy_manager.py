# slicut/proxy_manager.py
"""Background Proxy Media Generator & Resolver (VAAPI / NVENC / ultrafast x264)."""
import hashlib
import subprocess
import threading
from collections import deque
from pathlib import Path
from config import CONFIG
from logger import get_logger

_log = get_logger("slicut.proxy_manager")

try:
    from PySide6.QtCore import QObject, QThread, Signal
except Exception:
    QObject = object
    QThread = object
    Signal = None


def proxy_cache_path(filepath: str, target_height: int = 540, proxies_dir: str | None = None) -> Path:
    """Computes a deterministic cache path for a media file's proxy based on path, size, mtime, and height."""
    p = Path(filepath)
    try:
        st = p.stat()
        sig = f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}|{int(target_height)}"
    except OSError:
        sig = f"{filepath}|0|0|{int(target_height)}"
    h = hashlib.md5(sig.encode("utf-8", errors="ignore")).hexdigest()[:16]
    out_dir = Path(proxies_dir or CONFIG["PROXIES_DIR"])
    return out_dir / f"{p.stem[:24]}_{h}_{int(target_height)}p.mp4"


def build_proxy_ffmpeg_cmd(
    src_path: str,
    dst_path: str,
    target_height: int = 540,
    encoder_kind: str = "libx264",
    vaapi_device: str | None = None,
) -> list[str]:
    """Builds a lightweight low-latency scrubbing proxy FFmpeg command (small GOP -g 15 for instant seeks)."""
    th = max(240, min(1080, int(target_height)))
    th -= th % 2
    cmd = ["ffmpeg", "-y", "-v", "error", "-threads", "0"]

    if encoder_kind == "vaapi" and vaapi_device:
        cmd += [
            "-vaapi_device", vaapi_device,
            "-i", src_path,
            "-vf", f"scale=-2:{th},format=nv12,hwupload",
            "-c:v", "h264_vaapi", "-qp", "26", "-g", "15", "-bf", "0",
        ]
    elif encoder_kind == "nvenc":
        cmd += [
            "-i", src_path,
            "-vf", f"scale=-2:{th},format=yuv420p",
            "-c:v", "h264_nvenc", "-cq", "26", "-g", "15", "-bf", "0",
        ]
    else:
        cmd += [
            "-i", src_path,
            "-vf", f"scale=-2:{th},format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-g", "15", "-bf", "0",
        ]

    cmd += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst_path]
    return cmd


class ProxyManager(QObject):
    """Manages background proxy generation and instant path resolution for Preview (Export always uses original)."""
    if Signal is not None:
        proxy_ready = Signal(str, str)   # orig_path, proxy_path
        status_update = Signal(str)

    def __init__(self, settings_mgr, proxies_dir: str | None = None):
        super().__init__()
        self.settings = settings_mgr
        self.proxies_dir = Path(proxies_dir or CONFIG["PROXIES_DIR"])
        self.proxies_dir.mkdir(parents=True, exist_ok=True)
        self._map: dict[str, str] = {}
        self._queue: deque[str] = deque()
        self._queued_set: set[str] = set()
        self._lock = threading.Lock()
        self._stop_flag = False
        self._worker_thread: threading.Thread | None = None
        self._active_proc: subprocess.Popen | None = None

    def target_height(self) -> int:
        try:
            raw = int(self.settings.data.get("proxy_scale", 540))
            return max(240, min(720, raw))
        except Exception:
            return 540

    def is_proxy_playback_enabled(self) -> bool:
        return bool(self.settings.data.get("use_proxy_playback", False))

    def resolve_for_preview(self, filepath: str) -> str:
        """Returns the proxy path if Proxy Playback is ON and a valid proxy exists; otherwise original filepath."""
        if not filepath or not self.is_proxy_playback_enabled():
            return filepath
        with self._lock:
            p = self._map.get(filepath)
        if p and Path(p).exists():
            return p
        cand = proxy_cache_path(filepath, self.target_height(), str(self.proxies_dir))
        if cand.exists() and cand.stat().st_size > 1000:
            with self._lock:
                self._map[filepath] = str(cand)
            return str(cand)
        return filepath

    def has_proxy(self, filepath: str) -> bool:
        if not filepath:
            return False
        with self._lock:
            p = self._map.get(filepath)
        if p and Path(p).exists():
            return True
        cand = proxy_cache_path(filepath, self.target_height(), str(self.proxies_dir))
        return cand.exists() and cand.stat().st_size > 1000

    def enqueue_video(self, filepath: str):
        """Queues a video file for background proxy generation if enable_proxies is True."""
        if not filepath or not Path(filepath).exists():
            return
        if not bool(self.settings.data.get("enable_proxies", True)):
            return
        cand = proxy_cache_path(filepath, self.target_height(), str(self.proxies_dir))
        if cand.exists() and cand.stat().st_size > 1000:
            with self._lock:
                self._map[filepath] = str(cand)
            return
        with self._lock:
            if filepath in self._queued_set:
                return
            self._queued_set.add(filepath)
            self._queue.append(filepath)
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._stop_flag = False
                self._worker_thread = threading.Thread(target=self._run_loop, daemon=True)
                self._worker_thread.start()

    def _run_loop(self):
        from exporter import select_video_encoder

        while not self._stop_flag:
            with self._lock:
                if not self._queue:
                    return
                fp = self._queue.popleft()
            try:
                th = self.target_height()
                dst_p = proxy_cache_path(fp, th, str(self.proxies_dir))
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                tmp_p = dst_p.with_suffix(".tmp.mp4")

                if Signal is not None:
                    self.status_update.emit(f"Generating {th}p proxy: {Path(fp).name}...")

                enc_kind, vaapi_dev = select_video_encoder(self.settings.data)
                attempts = [(enc_kind, vaapi_dev)]
                if enc_kind != "libx264":
                    attempts.append(("libx264", None))

                ok = False
                for ek, vd in attempts:
                    if self._stop_flag:
                        break
                    cmd = build_proxy_ffmpeg_cmd(fp, str(tmp_p), target_height=th, encoder_kind=ek, vaapi_device=vd)
                    self._active_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    rc = self._active_proc.wait()
                    self._active_proc = None
                    if rc == 0 and tmp_p.exists() and tmp_p.stat().st_size > 1000:
                        tmp_p.replace(dst_p)
                        ok = True
                        break
                    if tmp_p.exists():
                        tmp_p.unlink(missing_ok=True)

                if ok:
                    with self._lock:
                        self._map[fp] = str(dst_p)
                    if Signal is not None:
                        self.proxy_ready.emit(fp, str(dst_p))
                        self.status_update.emit(f"Proxy ready ({th}p): {Path(fp).name}")
            except Exception as exc:
                _log.warning("Proxy generation failed for %s: %s", fp, exc)
            finally:
                with self._lock:
                    self._queued_set.discard(fp)

    def shutdown(self):
        self._stop_flag = True
        proc = self._active_proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception as exc:
                _log.debug("Proxy terminate fallback to kill: %s", exc)
                try:
                    proc.kill()
                except Exception as kill_exc:
                    _log.debug("Proxy kill note: %s", kill_exc)
