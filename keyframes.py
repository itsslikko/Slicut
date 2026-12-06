# slicut/keyframes.py

EASING_MODES = [
    "Linear",
    "Smooth (Ease In-Out)",
    "Punch (Fast Out)",
    "Slow Start (Ease In)",
    "Bounce",
    "Hold (Step)",
    "Custom Bezier",
]

BEZIER_PRESETS = {
    "Linear": (0.25, 0.25, 0.75, 0.75),
    "Smooth (Ease In-Out)": (0.42, 0.0, 0.58, 1.0),
    "Punch (Fast Out)": (0.16, 1.0, 0.30, 1.0),
    "Slow Start (Ease In)": (0.70, 0.0, 0.84, 0.0),
    "Bounce": (0.34, 1.45, 0.64, 1.0),
}


def cubic_bezier_y(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    t = max(0.0, min(1.0, t))
    lo, hi = 0.0, 1.0
    for _ in range(12):
        u = 0.5 * (lo + hi)
        inv = 1.0 - u
        x = 3.0 * inv * inv * u * x1 + 3.0 * inv * u * u * x2 + u * u * u
        if x < t:
            lo = u
        else:
            hi = u
    u = 0.5 * (lo + hi)
    inv = 1.0 - u
    return 3.0 * inv * inv * u * y1 + 3.0 * inv * u * u * y2 + u * u * u


def apply_easing(t: float, mode: str, bezier: tuple = (0.42, 0.0, 0.58, 1.0)) -> float:
    t = max(0.0, min(1.0, t))
    if mode == "Linear":
        return t
    if mode == "Smooth (Ease In-Out)":
        return t * t * (3.0 - 2.0 * t)
    if mode == "Punch (Fast Out)":
        return 1.0 - (1.0 - t) ** 3
    if mode == "Slow Start (Ease In)":
        return t ** 3
    if mode == "Bounce":
        if t < 1.0 / 2.75:
            return 7.5625 * t * t
        elif t < 2.0 / 2.75:
            t -= 1.5 / 2.75
            return 7.5625 * t * t + 0.75
        elif t < 2.5 / 2.75:
            t -= 2.25 / 2.75
            return 7.5625 * t * t + 0.9375
        else:
            t -= 2.625 / 2.75
            return 7.5625 * t * t + 0.984375
    if mode == "Hold (Step)":
        return 0.0 if t < 1.0 else 1.0
    if mode == "Custom Bezier":
        return cubic_bezier_y(t, *bezier)
    return t


def evaluate_property(base_val: float, kf_list: list[dict], local_t: float) -> float:
    if not kf_list:
        return base_val
    sorted_kfs = sorted(kf_list, key=lambda k: k["t"])
    if local_t <= sorted_kfs[0]["t"]:
        return float(sorted_kfs[0]["v"])
    if local_t >= sorted_kfs[-1]["t"]:
        return float(sorted_kfs[-1]["v"])

    for i in range(len(sorted_kfs) - 1):
        k0 = sorted_kfs[i]
        k1 = sorted_kfs[i + 1]
        if k0["t"] <= local_t <= k1["t"]:
            span = max(1e-5, k1["t"] - k0["t"])
            raw_t = (local_t - k0["t"]) / span
            bz = tuple(k0.get("bezier", (0.42, 0.0, 0.58, 1.0)))
            eased = apply_easing(raw_t, k0.get("ease", "Smooth (Ease In-Out)"), bz)
            return float(k0["v"] + (k1["v"] - k0["v"]) * eased)
    return base_val


def set_keyframe(
    kf_list: list[dict],
    local_t: float,
    value: float,
    ease: str = "Smooth (Ease In-Out)",
    bezier: tuple = (0.42, 0.0, 0.58, 1.0),
):
    for kf in kf_list:
        if abs(kf["t"] - local_t) <= 0.05:
            kf["v"] = float(value)
            kf["ease"] = ease
            kf["bezier"] = list(bezier)
            return
    kf_list.append({"t": round(local_t, 3), "v": float(value), "ease": ease, "bezier": list(bezier)})
    kf_list.sort(key=lambda k: k["t"])
