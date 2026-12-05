"""Pass/fail rules. Two kinds, both on every axis at once:

PARITY     engine vs the frozen Lightroom reference of the same case.
REGRESSION engine vs its own pinned scorecard, with tolerance >= the
           measured run-to-run noise.

The anti-Goodhart rule: a run passes only if NO gated metric fails. An
optimizer may trade freely inside the gates, never across them, so fringing
cannot be bought with sharpness (or the reverse) without a visible failure.

Thresholds marked JUDGMENT are starting values; the owner's blind A/B
calibration session (bench.calibrate) replaces them with fitted values.
"""

from __future__ import annotations

import math

# metric path -> (better, parity rule, regression abs tolerance)
#   better: "high" or "low"
#   parity rule: ("ratio", r) => test >= r * ref (high) ;
#                ("delta", d) => test <= ref + d (low) / test >= ref - d (high)
EDGE_GATES = {
    "mtf50p": ("high", ("ratio", 0.95), 0.005),  # JUDGMENT
    # Owner blind A/B session-1 (2026-12-05, 30 pairs, 7 decided): p99 edge
    # chroma predicted 7/7 choices; differences <= 3.3 C* (p75 of "can't
    # tell" pairs) went unseen, the smallest decided one was 7.2. The MEAN
    # agreed on only 3/7 (CA articles: lower mean, higher p99), so it is
    # reported but not gated. Small n: re-fit after the next session.
    "fringe_max_p99": ("low", ("delta", 3.3), 1.0),  # C*ab, OWNER-FIT (n=7)
    "overshoot_pct": ("low", ("delta", 5.0), 1.0),  # JUDGMENT
    "ca_area_px": ("low", ("delta", 0.1), 0.03),  # JUDGMENT
}
FULL_GATES = {
    "de.p95": ("low", ("delta", 0.5), 0.02),  # over the LR-vs-LR floor, JUDGMENT
    "de.mean": ("low", ("delta", 0.25), 0.01),  # JUDGMENT
}


def _get(d: dict, path: str):
    for k in path.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _parity(better: str, rule: tuple, test: float, ref: float, floor: float = 0.0) -> bool:
    kind, v = rule
    if better == "high":
        return test >= v * ref if kind == "ratio" else test >= ref - v
    # low / high_is_bad: lower is better
    return test <= ref * v if kind == "ratio" else test <= ref + floor + v


def parity(metrics: dict, ref_metrics: dict, gates: dict, floor: dict | None = None) -> dict:
    out = {}
    for path, (better, rule, _tol) in gates.items():
        t, r = _get(metrics, path), _get(ref_metrics, path)
        if t is None or r is None:
            continue
        if path.startswith("mtf") and (metrics.get("bright_clipped") or ref_metrics.get("bright_clipped")):
            out[path] = {"test": t, "ref": r, "pass": True, "note": "clipped edge: MTF not valid"}
            continue
        if not (math.isfinite(t) and math.isfinite(r)):
            # e.g. MTF50P of an ideal step never falls to 50 % below Nyquist
            out[path] = {"test": t, "ref": r, "pass": True, "note": "unmeasurable"}
            continue
        fl = (floor or {}).get(path, 0.0)
        out[path] = {"test": t, "ref": r, "pass": bool(_parity(better, rule, t, r, fl))}
    return out


def parity_vs_zero(metrics: dict, gates: dict, floor: dict | None = None) -> dict:
    """Full-frame metrics are already test-vs-ref distances: gate them against
    0 + the LR-vs-LR floor."""
    out = {}
    for path, (_better, (_kind, v), _tol) in gates.items():
        t = _get(metrics, path)
        if t is None:
            continue
        fl = (floor or {}).get(path, 0.0)
        out[path] = {"test": t, "limit": fl + v, "pass": bool(t <= fl + v)}
    return out


def regression(metrics: dict, baseline: dict, gates: dict, noise: dict | None = None) -> dict:
    out = {}
    for path, (better, _rule, tol) in gates.items():
        t, b = _get(metrics, path), _get(baseline, path)
        if t is None or b is None:
            continue
        if not (math.isfinite(t) and math.isfinite(b)):
            out[path] = {"test": t, "baseline": b, "pass": True, "note": "unmeasurable"}
            continue
        tol = max(tol, 3.0 * (noise or {}).get(path, 0.0))
        worse = (b - t) if better == "high" else (t - b)
        out[path] = {"test": t, "baseline": b, "tol": tol, "pass": bool(worse <= tol)}
    return out


def all_pass(*results: dict) -> bool:
    return all(v["pass"] for r in results for v in r.values())
