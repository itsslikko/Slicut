# slicut/kit_manager.py
import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from collections import OrderedDict
from pathlib import Path
from config import CONFIG, atomic_write_text
from logger import get_logger

_log = get_logger("slicut.kit_manager")

try:
    import numpy as np
    NUMPY_AVAILABLE = True
except Exception:
    np = None
    NUMPY_AVAILABLE = False

_LUT_CACHE: OrderedDict[str, tuple["np.ndarray", int]] = OrderedDict()
_MAX_LUT_CACHE = 24


def load_cube_lut(filepath: str):
    """Parses an industry-standard .cube 3D LUT file into a (size, size, size, 3) float32 array."""
    if not filepath or not NUMPY_AVAILABLE:
        return None
    p = Path(filepath)
    if not p.exists():
        return None
    key = str(p.resolve())
    if key in _LUT_CACHE:
        _LUT_CACHE.move_to_end(key)
        return _LUT_CACHE[key]

    size = 0
    rows = []
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.upper().startswith("LUT_3D_SIZE"):
                    parts = line.split()
                    if len(parts) >= 2:
                        size = int(parts[1])
                    continue
                if line[0].isalpha():
                    continue
                parts = line.split()
                if len(parts) >= 3:
                    rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
        if size <= 1 or len(rows) < size * size * size:
            return None
        # Standard .cube order: R varies fastest, then G, then B -> shape (B, G, R, 3)
        arr = np.array(rows[: size * size * size], dtype=np.float32).reshape((size, size, size, 3))
        arr = np.clip(arr, 0.0, 1.0)
        _LUT_CACHE[key] = (arr, size)
        if len(_LUT_CACHE) > _MAX_LUT_CACHE:
            _LUT_CACHE.popitem(last=False)
        return arr, size
    except Exception as exc:
        _log.warning("Failed to parse .cube LUT %s: %s", filepath, exc)
        return None


def apply_cube_lut_rgb(rgb: "np.ndarray", lut_path: str, intensity: float = 1.0) -> "np.ndarray":
    """Fast vectorized trilinear 3D LUT lookup on float32 RGB array in [0..1]."""
    if not lut_path or intensity <= 0.001 or not NUMPY_AVAILABLE:
        return rgb
    loaded = load_cube_lut(lut_path)
    if loaded is None:
        return rgb
    lut, size = loaded
    n = float(size - 1)
    r = np.clip(rgb[..., 0], 0.0, 1.0) * n
    g = np.clip(rgb[..., 1], 0.0, 1.0) * n
    b = np.clip(rgb[..., 2], 0.0, 1.0) * n

    r0 = np.floor(r).astype(np.int32)
    g0 = np.floor(g).astype(np.int32)
    b0 = np.floor(b).astype(np.int32)
    r1 = np.minimum(r0 + 1, size - 1)
    g1 = np.minimum(g0 + 1, size - 1)
    b1 = np.minimum(b0 + 1, size - 1)

    fr = (r - r0)[..., None]
    fg = (g - g0)[..., None]
    fb = (b - b0)[..., None]

    c000 = lut[b0, g0, r0]
    c001 = lut[b0, g0, r1]
    c010 = lut[b0, g1, r0]
    c011 = lut[b0, g1, r1]
    c100 = lut[b1, g0, r0]
    c101 = lut[b1, g0, r1]
    c110 = lut[b1, g1, r0]
    c111 = lut[b1, g1, r1]

    c00 = c000 * (1.0 - fr) + c001 * fr
    c01 = c010 * (1.0 - fr) + c011 * fr
    c10 = c100 * (1.0 - fr) + c101 * fr
    c11 = c110 * (1.0 - fr) + c111 * fr

    c0 = c00 * (1.0 - fg) + c01 * fg
    c1 = c10 * (1.0 - fg) + c11 * fg
    mapped = c0 * (1.0 - fb) + c1 * fb

    mix = max(0.0, min(1.0, float(intensity)))
    return np.clip(rgb * (1.0 - mix) + mapped * mix, 0.0, 1.0)



KIT_SCHEMA_VERSION = 2
SUPPORTED_FONT_EXTS = (".ttf", ".otf", ".woff2")


def compare_versions(v1: str, v2: str) -> int:
    """Compares two dotted semantic version strings. Returns -1 if v1 < v2, 0 if equal, 1 if v1 > v2."""
    def _parts(v: str) -> list[int]:
        nums = re.findall(r"\d+", str(v or "0"))
        return [int(x) for x in nums] if nums else [0]

    a, b = _parts(v1), _parts(v2)
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def apply_motion_preset_to_clip(clip, preset: dict, playhead_sec: float) -> int:
    """Applies a Kit Keyframe Motion Preset onto a visual clip starting at playhead_sec.
    Each keyframe entry supports:
      - dt: relative time offset in seconds from playhead (or clip start)
      - v: target value
      - mode: 'mul' (multiply clip's current prop), 'add' (offset clip's current prop), or 'abs' (direct value)
      - ease / bezier: optional easing curve settings
    Returns the number of keyframes written."""
    from keyframes import set_keyframe

    if clip is None or not isinstance(preset, dict):
        return 0
    kf_spec = preset.get("keyframes")
    if not isinstance(kf_spec, dict) or not kf_spec:
        return 0

    clip_start = float(getattr(clip, "start_sec", 0.0))
    clip_dur = max(0.1, float(getattr(clip, "duration_sec", 4.0)))
    anchor = str(preset.get("anchor", "playhead")).lower()
    base_lt = 0.0 if anchor == "clip_start" else max(0.0, min(clip_dur, float(playhead_sec) - clip_start))

    written = 0
    if not hasattr(clip, "keyframes") or clip.keyframes is None:
        clip.keyframes = {}

    for prop, points in kf_spec.items():
        if not isinstance(points, list) or not points:
            continue
        base_val = float(getattr(clip, prop, 1.0 if "scale" in prop else 0.0))
        track = clip.keyframes.setdefault(prop, [])
        for pt in points:
            if not isinstance(pt, dict):
                continue
            dt = float(pt.get("dt", 0.0))
            raw_v = float(pt.get("v", base_val))
            mode = str(pt.get("mode", "abs")).lower()
            if mode == "mul":
                val = round(base_val * raw_v, 4)
            elif mode == "add":
                val = round(base_val + raw_v, 4)
            else:
                val = round(raw_v, 4)
            ease = str(pt.get("ease", "Smooth (Ease In-Out)"))
            bz = tuple(pt.get("bezier", (0.42, 0.0, 0.58, 1.0)))
            t_kf = max(0.0, min(clip_dur, round(base_lt + dt, 3)))
            set_keyframe(track, t_kf, val, ease, bz)
            written += 1

    return written




def compute_file_sha256(filepath: str | Path) -> str:
    """Computes the lowercase SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def extract_clip_motion_preset(clip, name: str, description: str = "") -> dict | None:
    """Extracts transform keyframes from a clip into a reusable Kit Motion Preset (relative to first keyframe)."""
    if clip is None:
        return None
    kfs = getattr(clip, "keyframes", None) or {}
    props = ("pos_x", "pos_y", "scale", "scale_x", "scale_y", "rotation", "opacity")
    all_ts = [float(pt["t"]) for p in props for pt in (kfs.get(p) or []) if isinstance(pt, dict) and "t" in pt]
    if not all_ts:
        return None
    t0 = min(all_ts)
    out_kf = {}
    for p in props:
        pts = kfs.get(p) or []
        if not pts:
            continue
        sorted_pts = sorted(pts, key=lambda x: float(x.get("t", 0.0)))
        base_v = float(sorted_pts[0].get("v", 1.0 if "scale" in p else 0.0))
        rel_list = []
        for pt in sorted_pts:
            dt = round(max(0.0, float(pt.get("t", 0.0)) - t0), 3)
            v = float(pt.get("v", base_v))
            if "scale" in p and abs(base_v) > 1e-4:
                mode, enc_v = "mul", round(v / base_v, 4)
            elif p in ("pos_x", "pos_y", "rotation"):
                mode, enc_v = "add", round(v - base_v, 4)
            else:
                mode, enc_v = "abs", round(v, 4)
            rel_list.append({
                "dt": dt,
                "v": enc_v,
                "mode": mode,
                "ease": str(pt.get("ease", "Smooth (Ease In-Out)")),
                "bezier": list(pt.get("bezier", [0.42, 0.0, 0.58, 1.0])),
            })
        if rel_list:
            out_kf[p] = rel_list
    if not out_kf:
        return None
    return {
        "name": name.strip() or "Custom Motion",
        "description": description or "Extracted from timeline clip keyframes",
        "anchor": "playhead",
        "keyframes": out_kf,
    }


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "kit").strip().lower()).strip("_")
    return s or "kit"


class KitManager:
    """Manages installed .slicutpack / .zip Creator Kits in ~/.config/slicut/kits/."""

    def __init__(self, kits_dir: str | None = None, starter_dir: str | None = None):
        self.kits_dir = Path(kits_dir or CONFIG["KITS_DIR"])
        self.starter_dir = Path(starter_dir or CONFIG["STARTER_KITS_DIR"])
        self.kits_dir.mkdir(parents=True, exist_ok=True)
        self.kits: list[dict] = []
        self._loaded_font_families: dict[str, list[str]] = {}
        self.reload()

    def reload(self) -> list[dict]:
        self.kits = []
        if not self.kits_dir.exists():
            return self.kits
        for sub in sorted(self.kits_dir.iterdir()):
            if not sub.is_dir():
                continue
            mf = sub / "manifest.json"
            if not mf.exists():
                continue
            try:
                kit = self._load_kit_folder(sub)
                if kit:
                    self.kits.append(kit)
            except Exception as exc:
                _log.warning("Skipping invalid kit %s: %s", sub.name, exc)
        return self.kits

    def _load_kit_folder(self, folder: Path) -> dict | None:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        kid = manifest.get("id") or folder.name
        thumb_rel = manifest.get("thumbnail", "thumb.png")
        thumb_path = str(folder / thumb_rel) if (folder / thumb_rel).exists() else ""

        def read_json(fname: str) -> list:
            p = folder / fname
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    return data if isinstance(data, list) else []
                except Exception:
                    return []
            return []

        fx_presets = read_json("fx_presets.json")
        audio_presets = read_json("audio_presets.json")
        text_presets = read_json("text_presets.json")
        mograph_templates = read_json("mograph_templates.json")
        motion_presets = read_json("motion_presets.json")
        themes = read_json("themes.json")
        color_presets = read_json("color_presets.json")
        project_templates = read_json("project_templates.json")

        # Bundled fonts inside fonts/
        fonts = []
        fonts_dir = folder / "fonts"
        if fonts_dir.exists():
            for ff in sorted(fonts_dir.iterdir()):
                if ff.is_file() and ff.suffix.lower() in SUPPORTED_FONT_EXTS:
                    fonts.append({
                        "name": ff.stem.replace("_", " ").replace("-", " ").title(),
                        "path": str(ff),
                        "kit_id": kid,
                    })

        # Transitions with resolved luma_map paths
        transitions = []
        for tr in read_json("transitions.json"):
            item = dict(tr)
            lm = item.get("luma_map", "")
            if lm:
                abs_lm = folder / lm
                if abs_lm.exists():
                    item["luma_map"] = str(abs_lm)
            item["kit_id"] = kid
            transitions.append(item)

        # .cube LUT files inside luts/ or root
        luts = []
        for lut_f in sorted(folder.rglob("*.cube")):
            luts.append({
                "name": lut_f.stem.replace("_", " ").title(),
                "path": str(lut_f),
                "kit_id": kid,
            })

        # SFX audio files inside sfx/
        sfx = []
        sfx_dir = folder / "sfx"
        if sfx_dir.exists():
            for af in sorted(sfx_dir.iterdir()):
                if af.suffix.lower() in (".wav", ".mp3", ".ogg", ".flac", ".m4a"):
                    sfx.append({
                        "name": af.stem.replace("_", " ").title(),
                        "path": str(af),
                        "kit_id": kid,
                    })

        # Overlay media files inside overlays/
        overlays = []
        ov_dir = folder / "overlays"
        if ov_dir.exists():
            for ov in sorted(ov_dir.iterdir()):
                if ov.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mov"):
                    overlays.append({
                        "name": ov.stem.replace("_", " ").title(),
                        "path": str(ov),
                        "kit_id": kid,
                    })

        min_ver = str(manifest.get("min_slicut_version", "3.2.0") or "3.2.0")
        compatible = compare_versions(CONFIG.get("APP_VERSION", "3.8.0"), min_ver) >= 0
        raw_tags = manifest.get("tags", [])
        tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []

        return {
            "id": kid,
            "schema_version": int(manifest.get("schema_version", 1) or 1),
            "min_slicut_version": min_ver,
            "compatible": compatible,
            "tags": tags,
            "license": str(manifest.get("license", "CC-BY-4.0") or "CC-BY-4.0"),
            "name": manifest.get("name", folder.name),
            "author": manifest.get("author", "SliCut Community"),
            "version": str(manifest.get("version", "1.0") or "1.0"),
            "description": manifest.get("description", ""),
            "color": manifest.get("color", "#E53935"),
            "enabled": bool(manifest.get("enabled", True)),
            "folder": str(folder),
            "thumbnail": thumb_path,
            "fx_presets": fx_presets,
            "motion_presets": motion_presets,
            "transitions": transitions,
            "text_presets": text_presets,
            "audio_presets": audio_presets,
            "mograph_templates": mograph_templates,
            "themes": themes,
            "color_presets": color_presets,
            "project_templates": project_templates,
            "luts": luts,
            "sfx": sfx,
            "overlays": overlays,
            "fonts": fonts,
        }

    def list_starter_packs(self) -> list[Path]:
        if not self.starter_dir.exists():
            return []
        return sorted([p for p in self.starter_dir.iterdir() if p.suffix.lower() in (".slicutpack", ".zip")])

    def peek_kit_archive(self, archive_path: str) -> tuple[str, dict]:
        """Reads manifest.json from a kit archive without extracting anything. Returns (kit_id, manifest)."""
        src = Path(archive_path)
        if not src.exists():
            raise FileNotFoundError(f"Kit archive not found: {archive_path}")
        with zipfile.ZipFile(src, "r") as zf:
            manifest_entry = next((n for n in zf.namelist() if n.endswith("manifest.json")), None)
            if not manifest_entry:
                raise ValueError("Invalid kit archive: missing manifest.json")
            manifest = json.loads(zf.read(manifest_entry).decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("Invalid kit archive: manifest.json must be a JSON object")
            kid = _slugify(manifest.get("id") or manifest.get("name") or src.stem)
            return kid, manifest

    def has_kit(self, kit_id: str) -> bool:
        return (self.kits_dir / kit_id).exists() or any(k["id"] == kit_id for k in self.kits)

    def import_kit_archive(
        self,
        archive_path: str,
        allow_overwrite: bool = True,
        max_uncompressed_bytes: int | None = None,
        max_file_count: int | None = None,
    ) -> dict:
        """Atomically validates and installs a .slicutpack or .zip archive into ~/.config/slicut/kits/.
        - Extracts into a temporary staging folder first so a failed/corrupt archive never deletes an existing kit.
        - Enforces total uncompressed size and file count caps (ZIP-bomb protection).
        - Skips symlinks and blocks path traversal ('..') or absolute paths."""
        src = Path(archive_path)
        if not src.exists():
            raise FileNotFoundError(f"Kit archive not found: {archive_path}")

        max_bytes = (
            int(max_uncompressed_bytes)
            if max_uncompressed_bytes is not None
            else int(CONFIG.get("MAX_KIT_UNCOMPRESSED_MB", 250)) * 1024 * 1024
        )
        max_files = (
            int(max_file_count)
            if max_file_count is not None
            else int(CONFIG.get("MAX_KIT_FILE_COUNT", 500))
        )

        self.kits_dir.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix=".kit_stage_", dir=str(self.kits_dir)))
        backup_dir: Path | None = None

        try:
            with zipfile.ZipFile(src, "r") as zf:
                names = zf.namelist()
                manifest_entry = next((n for n in names if n.endswith("manifest.json")), None)
                if not manifest_entry:
                    raise ValueError("Invalid kit archive: missing manifest.json")
                manifest = json.loads(zf.read(manifest_entry).decode("utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("Invalid kit archive: manifest.json must be a JSON object")
                prefix = manifest_entry[: -len("manifest.json")]
                kid = _slugify(manifest.get("id") or manifest.get("name") or src.stem)
                dest = self.kits_dir / kid

                if dest.exists() and not allow_overwrite:
                    raise FileExistsError(f"Kit '{kid}' is already installed.")

                file_count = 0
                total_bytes = 0
                stage_resolved = stage_dir.resolve()

                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    # Skip symlink entries inside ZIP archives
                    mode = (member.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        _log.warning("Skipping symlink entry in kit archive: %s", member.filename)
                        continue
                    if prefix and not member.filename.startswith(prefix):
                        continue
                    rel = member.filename[len(prefix):] if prefix else member.filename
                    if not rel or rel.startswith("/") or rel.startswith("\\") or ".." in Path(rel).parts:
                        _log.warning("Skipping unsafe path in kit archive: %s", member.filename)
                        continue

                    file_count += 1
                    if file_count > max_files:
                        raise ValueError(f"Kit archive exceeds maximum file count limit ({max_files}).")
                    if member.file_size > max_bytes or (total_bytes + member.file_size) > max_bytes:
                        raise ValueError(f"Kit archive exceeds maximum uncompressed size limit ({max_bytes // (1024 * 1024)} MB).")

                    target = (stage_dir / rel).resolve()
                    if stage_resolved not in target.parents:
                        _log.warning("Skipping escaping path in kit archive: %s", member.filename)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as rfh, open(target, "wb") as wfh:
                        while True:
                            chunk = rfh.read(65536)
                            if not chunk:
                                break
                            total_bytes += len(chunk)
                            if total_bytes > max_bytes:
                                raise ValueError(f"Kit archive exceeded maximum uncompressed size ({max_bytes // (1024 * 1024)} MB) during extraction.")
                            wfh.write(chunk)

            # Validate staged kit before touching any existing installation
            validated = self._load_kit_folder(stage_dir)
            if not validated:
                raise RuntimeError("Staged kit failed validation.")

            if dest.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix=f".kit_bak_{kid}_", dir=str(self.kits_dir)))
                backup_dir.rmdir()
                dest.rename(backup_dir)

            try:
                stage_dir.rename(dest)
            except Exception:
                if backup_dir and backup_dir.exists() and not dest.exists():
                    backup_dir.rename(dest)
                raise
            finally:
                if backup_dir and backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
        except Exception:
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            raise

        self.reload()
        for k in self.kits:
            if k["id"] == kid:
                return k
        raise RuntimeError("Kit extracted but could not be loaded.")

    def delete_kit(self, kit_id: str) -> bool:
        for k in self.kits:
            if k["id"] == kit_id:
                folder = Path(k["folder"])
                if folder.exists():
                    shutil.rmtree(folder)
                self.reload()
                return True
        return False

    def set_kit_enabled(self, kit_id: str, enabled: bool):
        for k in self.kits:
            if k["id"] == kit_id:
                mf = Path(k["folder"]) / "manifest.json"
                if mf.exists():
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    data["enabled"] = bool(enabled)
                    mf.write_text(json.dumps(data, indent=2), encoding="utf-8")
                k["enabled"] = bool(enabled)
                break

    def export_custom_kit(
        self,
        out_path: str,
        name: str,
        color: str,
        description: str,
        text_presets: list[dict],
        mograph_templates: list[dict],
        fx_presets: list[dict] | None = None,
        motion_presets: list[dict] | None = None,
        audio_presets: list[dict] | None = None,
        themes: list[dict] | None = None,
        color_presets: list[dict] | None = None,
        project_templates: list[dict] | None = None,
        transitions: list[dict] | None = None,
        lut_files: list[str] | None = None,
        sfx_files: list[str] | None = None,
        overlay_files: list[str] | None = None,
        font_files: list[str] | None = None,
        thumb_path: str = "",
        author: str = "Custom SliCut Creator",
        version: str = "1.0",
        tags: list[str] | None = None,
        license_name: str = "CC-BY-4.0",
    ) -> str:
        """Packages user-created presets and media into a Schema v2 .slicutpack ZIP."""
        out = Path(out_path)
        if out.suffix.lower() not in (".slicutpack", ".zip"):
            out = out.with_suffix(".slicutpack")
        out.parent.mkdir(parents=True, exist_ok=True)
        has_thumb = bool(thumb_path and Path(thumb_path).is_file())
        manifest = {
            "schema_version": KIT_SCHEMA_VERSION,
            "min_slicut_version": CONFIG.get("APP_VERSION", "4.0.0"),
            "id": _slugify(name),
            "name": name,
            "author": author or "Custom SliCut Creator",
            "version": str(version or "1.0"),
            "license": license_name or "CC-BY-4.0",
            "tags": list(tags or ["custom"]),
            "description": description or "Custom SliCut Creator Kit",
            "color": color or "#E53935",
            "enabled": True,
        }
        if has_thumb:
            manifest["thumbnail"] = "thumb" + Path(thumb_path).suffix.lower()

        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            if has_thumb:
                zf.write(thumb_path, arcname=manifest["thumbnail"])
            if text_presets:
                zf.writestr("text_presets.json", json.dumps(text_presets, indent=2))
            if mograph_templates:
                zf.writestr("mograph_templates.json", json.dumps(mograph_templates, indent=2))
            if fx_presets:
                zf.writestr("fx_presets.json", json.dumps(fx_presets, indent=2))
            if motion_presets:
                zf.writestr("motion_presets.json", json.dumps(motion_presets, indent=2))
            if audio_presets:
                zf.writestr("audio_presets.json", json.dumps(audio_presets, indent=2))
            if themes:
                zf.writestr("themes.json", json.dumps(themes, indent=2))
            if color_presets:
                zf.writestr("color_presets.json", json.dumps(color_presets, indent=2))
            if project_templates:
                zf.writestr("project_templates.json", json.dumps(project_templates, indent=2))
            if transitions:
                clean_trs = []
                seen_wipes = set()
                for tr in transitions:
                    t_item = dict(tr)
                    t_item.pop("kit_id", None)
                    lm = str(t_item.get("luma_map", "") or "")
                    if lm and Path(lm).is_file():
                        wp = Path(lm)
                        arc_w = wp.name
                        if arc_w in seen_wipes:
                            arc_w = f"{wp.stem}_{len(seen_wipes)}{wp.suffix}"
                        seen_wipes.add(arc_w)
                        zf.write(wp, arcname=f"wipes/{arc_w}")
                        t_item["luma_map"] = f"wipes/{arc_w}"
                    clean_trs.append(t_item)
                zf.writestr("transitions.json", json.dumps(clean_trs, indent=2))

            for folder_name, flist in (
                ("luts", lut_files or []),
                ("sfx", sfx_files or []),
                ("overlays", overlay_files or []),
                ("fonts", font_files or []),
            ):
                seen_names = set()
                for fp in flist:
                    p = Path(fp)
                    if not p.is_file():
                        continue
                    arc_name = p.name
                    if arc_name in seen_names:
                        arc_name = f"{p.stem}_{len(seen_names)}{p.suffix}"
                    seen_names.add(arc_name)
                    zf.write(p, arcname=f"{folder_name}/{arc_name}")
        return str(out)

    def get_all_enabled_transitions(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("transitions", []))
        return out

    def get_all_enabled_text_presets(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("text_presets", []))
        return out

    def get_all_enabled_luts(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("luts", []))
        return out

    def get_all_enabled_motion_presets(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("motion_presets", []))
        return out

    def get_all_enabled_mograph_templates(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("mograph_templates", []))
        return out

    def get_all_enabled_fonts(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("fonts", []))
        return out

    def load_enabled_fonts(self) -> list[str]:
        """Registers bundled .ttf/.otf fonts from all enabled kits with Qt's QFontDatabase.
        Returns sorted unique loaded font family names."""
        try:
            from PySide6.QtGui import QFontDatabase
        except Exception:
            return []

        families: list[str] = []
        seen: set[str] = set()
        for font_entry in self.get_all_enabled_fonts():
            fp = str(font_entry.get("path", "") or "")
            if not fp or not Path(fp).exists():
                continue
            if fp not in self._loaded_font_families:
                fid = QFontDatabase.addApplicationFont(fp)
                if fid >= 0:
                    fams = list(QFontDatabase.applicationFontFamilies(fid))
                    self._loaded_font_families[fp] = fams
                    if fams:
                        font_entry["family"] = fams[0]
                else:
                    _log.warning("Could not load bundled kit font: %s", fp)
                    self._loaded_font_families[fp] = []
            else:
                fams = self._loaded_font_families[fp]
                if fams:
                    font_entry["family"] = fams[0]
            for fam in self._loaded_font_families.get(fp, []):
                if fam not in seen:
                    seen.add(fam)
                    families.append(fam)
        return sorted(families)

    def get_all_enabled_themes(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("themes", []))
        return out

    def get_all_enabled_color_presets(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("color_presets", []))
        return out

    def get_all_enabled_project_templates(self) -> list[dict]:
        out = []
        for k in self.kits:
            if k.get("enabled", True):
                out.extend(k.get("project_templates", []))
        return out

    def create_local_kit(
        self,
        name: str,
        author: str = "SliCut Creator",
        color: str = "#E53935",
        description: str = "Personal SliCut Creator Kit",
    ) -> dict:
        """Creates an empty editable kit folder directly in ~/.config/slicut/kits/."""
        kid = _slugify(name)
        folder = self.kits_dir / kid
        folder.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": KIT_SCHEMA_VERSION,
            "min_slicut_version": CONFIG.get("APP_VERSION", "4.0.0"),
            "id": kid,
            "name": name.strip() or "My Kit",
            "author": author,
            "version": "1.0",
            "license": "CC-BY-4.0",
            "tags": ["custom"],
            "description": description,
            "color": color,
            "enabled": True,
        }
        atomic_write_text(folder / "manifest.json", json.dumps(manifest, indent=2), keep_backup=False)
        self.reload()
        for k in self.kits:
            if k["id"] == kid:
                return k
        raise RuntimeError("Could not load newly created local kit.")

    def append_asset_to_local_kit(self, kit_id: str, asset_file: str, item: dict) -> bool:
        """Appends a preset dict (FX, Audio, Motion, Color, Text, Theme, Template) to an installed kit JSON file."""
        allowed = {
            "fx_presets.json", "audio_presets.json", "motion_presets.json",
            "text_presets.json", "color_presets.json", "themes.json",
            "project_templates.json", "mograph_templates.json",
        }
        if asset_file not in allowed:
            raise ValueError(f"Unsupported kit asset file: {asset_file}")
        kit = next((k for k in self.kits if k["id"] == kit_id), None)
        if not kit:
            return False
        target = Path(kit["folder"]) / asset_file
        items = []
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    items = loaded
            except Exception:
                items = []
        items.append(dict(item))
        atomic_write_text(target, json.dumps(items, indent=2), keep_backup=False)
        self.reload()
        return True
