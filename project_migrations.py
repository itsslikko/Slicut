# slicut/project_migrations.py
"""Schema versioning and non-destructive step-by-step migrations for .slicut.json projects."""
import copy

CURRENT_SCHEMA_VERSION = 2

DEFAULT_TRACKS = [
    {"name": "V3", "type": "video", "visible": True, "locked": False},
    {"name": "V2", "type": "video", "visible": True, "locked": False},
    {"name": "V1", "type": "video", "visible": True, "locked": False},
    {"name": "A1", "type": "audio", "visible": True, "locked": False},
    {"name": "A2", "type": "audio", "visible": True, "locked": False},
]

DEFAULT_COLOR_GRADING = {
    "exposure": 0,
    "contrast": 0,
    "saturation": 0,
    "temperature": 0,
    "gamma": 0,
    "lut_path": "",
    "lut_intensity": 100,
}


def validate_project_structure(data) -> None:
    """Raises ValueError if project JSON is structurally corrupted."""
    if not isinstance(data, dict):
        raise ValueError("Project file root must be a JSON object.")
    if "clips" in data and not isinstance(data["clips"], list):
        raise ValueError("Project 'clips' field must be a list.")
    if "tracks" in data and not isinstance(data["tracks"], list):
        raise ValueError("Project 'tracks' field must be a list.")
    if "markers" in data and not isinstance(data["markers"], list):
        raise ValueError("Project 'markers' field must be a list.")
    if "media_bin" in data and data["media_bin"] is not None and not isinstance(data["media_bin"], dict):
        raise ValueError("Project 'media_bin' field must be an object.")
    for idx, cd in enumerate(data.get("clips") or []):
        if not isinstance(cd, dict):
            raise ValueError(f"Project clip at index {idx} is corrupted (expected object).")


def _migrate_v0_to_v1(data: dict) -> dict:
    """Upgrades pre-schema_version (v2.x - v3.5.x) projects to schema v1."""
    if not data.get("tracks"):
        data["tracks"] = copy.deepcopy(DEFAULT_TRACKS)
    if "markers" not in data or data["markers"] is None:
        data["markers"] = []
    if "clips" not in data or data["clips"] is None:
        data["clips"] = []
    if "color_grading_apply_to_all" not in data:
        data["color_grading_apply_to_all"] = True
    mb = data.get("media_bin")
    if not isinstance(mb, dict):
        data["media_bin"] = {"folders": [], "items": []}
    else:
        mb.setdefault("folders", [])
        mb.setdefault("items", [])
    data["schema_version"] = 1
    return data


def _normalize_clip_v2(cd: dict) -> None:
    if not isinstance(cd.get("keyframes"), dict):
        cd["keyframes"] = {}
    if not isinstance(cd.get("fx_stack"), list):
        cd["fx_stack"] = []
    if not isinstance(cd.get("audio_fx_stack"), list):
        cd["audio_fx_stack"] = []
    if not isinstance(cd.get("color_grading"), dict):
        cd["color_grading"] = {}
    if not isinstance(cd.get("chroma_key"), dict):
        cd["chroma_key"] = {"enabled": False}
    if not isinstance(cd.get("sub_clips"), list):
        cd["sub_clips"] = []
    for sc in cd["sub_clips"]:
        if isinstance(sc, dict):
            _normalize_clip_v2(sc)


def _migrate_v1_to_v2(data: dict) -> dict:
    """Upgrades schema v1 -> v2: normalizes global color grading & clip collections without dropping unknown keys."""
    cg = data.get("color_grading")
    if not isinstance(cg, dict):
        cg = {}
    merged_cg = dict(DEFAULT_COLOR_GRADING)
    merged_cg.update(cg)
    data["color_grading"] = merged_cg

    for cd in data.get("clips") or []:
        if isinstance(cd, dict):
            _normalize_clip_v2(cd)

    data["schema_version"] = 2
    return data


_MIGRATIONS = {
    0: _migrate_v0_to_v1,
    1: _migrate_v1_to_v2,
}


def migrate(data: dict) -> dict:
    """Validates and upgrades a project dict to CURRENT_SCHEMA_VERSION, preserving all unknown fields."""
    validate_project_structure(data)
    out = copy.deepcopy(data)
    raw_ver = out.get("schema_version", 0)
    try:
        ver = int(raw_ver)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid project schema_version: {raw_ver!r}") from exc

    if ver < 0:
        raise ValueError(f"Negative project schema_version: {ver}")

    while ver < CURRENT_SCHEMA_VERSION:
        step = _MIGRATIONS.get(ver)
        if step is None:
            break
        out = step(out)
        ver = int(out.get("schema_version", ver + 1))

    return out
