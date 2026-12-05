"""Slanted-edge analysis: sharpness, overshoot, lateral CA, edge fringing.

All functions take a region of interest holding ONE straight edge that is
near-vertical (within ~20 deg). Pass ``transpose=True`` for a near-horizontal
edge. The edge is located once on linear luminance and the same geometry is
reused for every channel, so per-channel ESFs are directly comparable
(that is what makes the CA area meaningful).

Method sources (checked 2026-12-05):
- ISO 12233 slanted-edge e-SFR: per-row edge centroid, line fit, projection
  onto a 4x super-sampled axis -> ESF -> LSF -> |FFT| -> MTF.
- MTF50 = frequency where MTF is 50% of its low-frequency value; MTF50P =
  50% of its PEAK, less sensitive to strong sharpening; oversharpening =
  100% x (MTF(f_eql) - 1), f_eql = 0.15 c/p if MTF50 >= 0.2 c/p else
  0.6 x MTF50; > ~30% = halos may be visible. (imatest.com/sharpening)
- Lateral CA (area) = integral of (max - min) of the normalised R,G,B edge
  profiles, in pixels; "% of centre distance" = 100 x area / distance from
  image centre; < 0.04 insignificant, 0.04-0.08 low, 0.08-0.15 moderate,
  > 0.15 strong. (imatest.com/docs/sfr_chromatic)
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .colorsci import chroma, srgb_eotf, srgb_to_lab

OVERSAMPLE = 4
PLATEAU_PX = 10.0  # |distance| beyond which a side counts as plateau
BAND_PX = 8.0  # fringe band half-width on each side of the edge


@dataclass
class EdgeGeometry:
    a: float  # slope: x_edge = a * row + b (ROI coordinates)
    b: float
    dist: np.ndarray  # signed distance of every ROI pixel from the edge (px)
    bright_positive: bool  # True if the bright side has dist > 0


def _luma_lin(rgb: np.ndarray) -> np.ndarray:
    lin = srgb_eotf(rgb)
    return lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722


def locate_edge(rgb: np.ndarray) -> EdgeGeometry:
    """Fit the edge line from per-row derivative centroids of linear luma."""
    plane = _luma_lin(rgb)
    h, w = plane.shape
    d = np.abs(np.diff(plane, axis=1))
    xs = np.arange(d.shape[1]) + 0.5
    ws = d.sum(axis=1)
    ok = ws > 1e-9
    if ok.sum() < 8:
        raise ValueError("no edge found in ROI")
    cen = (d[ok] * xs).sum(axis=1) / ws[ok]
    rows = np.arange(h)[ok].astype(np.float64)
    a, b = np.polyfit(rows, cen, 1)
    # one refinement pass: re-centroid inside a +-12 px window of the fit
    yy, xx = np.indices(d.shape)
    win = np.abs(xx + 0.5 - (a * yy + b)) <= 12
    dw = np.where(win, d, 0.0)
    ws = dw.sum(axis=1)
    ok = ws > 1e-9
    cen = (dw[ok] * xs).sum(axis=1) / ws[ok]
    a, b = np.polyfit(np.arange(h)[ok].astype(np.float64), cen, 1)
    yy, xx = np.indices((h, w))
    # perpendicular distance, positive to the right of the line
    dist = (xx - (a * yy + b)) / np.sqrt(1 + a * a)
    right = plane[dist > PLATEAU_PX].mean()
    left = plane[dist < -PLATEAU_PX].mean()
    return EdgeGeometry(float(a), float(b), dist, bool(right > left))


def _esf(plane: np.ndarray, geo: EdgeGeometry) -> tuple[np.ndarray, np.ndarray]:
    """Super-sampled ESF, oriented dark -> bright. Returns (x_px, esf)."""
    dist = geo.dist if geo.bright_positive else -geo.dist
    lo, hi = dist.min(), dist.max()
    n = int(np.ceil((hi - lo) * OVERSAMPLE))
    idx = np.clip(((dist - lo) * OVERSAMPLE).astype(int), 0, n - 1).ravel()
    s = np.bincount(idx, weights=plane.ravel(), minlength=n)
    c = np.bincount(idx, minlength=n).astype(np.float64)
    good = c > 0
    x = lo + (np.arange(n) + 0.5) / OVERSAMPLE
    esf = np.interp(x, x[good], s[good] / c[good])
    return x, esf


def _normalise(x: np.ndarray, esf: np.ndarray) -> np.ndarray:
    dark = np.median(esf[x < -PLATEAU_PX])
    bright = np.median(esf[x > PLATEAU_PX])
    span = bright - dark
    if abs(span) < 1e-9:
        return np.zeros_like(esf)
    return (esf - dark) / span


def mtf_from_esf(x: np.ndarray, esf: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """MTF (normalised to DC) from a super-sampled ESF; freq in cycles/pixel."""
    keep = np.abs(x) <= max(PLATEAU_PX * 2, 24.0)
    e = esf[keep]
    lsf = np.diff(e)
    win = np.hanning(lsf.size)
    m = np.abs(np.fft.rfft(lsf * win))
    f = np.fft.rfftfreq(lsf.size, d=1.0 / OVERSAMPLE)
    # derivative (finite difference) correction, as in ISO 12233 sfrmat
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.sinc(f / OVERSAMPLE)
        m = np.where(corr > 0.1, m / corr, m)
    if m[0] <= 0:
        return f, np.zeros_like(m)
    return f, m / m[0]


def _crossing(f: np.ndarray, m: np.ndarray, level: float, start: int = 0) -> float:
    below = np.where(m[start:] <= level)[0]
    if below.size == 0:
        return float("nan")
    j = start + below[0]
    if j == 0:
        return float(f[0])
    f0, f1, m0, m1 = f[j - 1], f[j], m[j - 1], m[j]
    return float(f1 if m0 == m1 else f0 + (level - m0) * (f1 - f0) / (m1 - m0))


def edge_metrics(rgb: np.ndarray, *, roi_center_from_image_center: float | None = None) -> dict:
    """Family A metrics for one edge ROI (display-encoded sRGB in [0, 1]).

    Sharpness and overshoot are computed on linear luminance; CA on the three
    linear channels; fringing on CIELAB chroma (display-relevant).
    """
    geo = locate_edge(rgb)
    lin = srgb_eotf(rgb)
    x, esf = _esf(_luma_lin(rgb), geo)
    n = _normalise(x, esf)
    f, m = mtf_from_esf(x, n)
    pk = int(np.argmax(m))
    mtf50 = _crossing(f, m, 0.5)
    mtf50p = _crossing(f, m, 0.5 * m[pk], start=pk)
    f_eql = 0.15 if (np.isfinite(mtf50) and mtf50 >= 0.2) else 0.6 * mtf50
    oversharp = float(100.0 * (np.interp(f_eql, f, m) - 1.0)) if np.isfinite(f_eql) else float("nan")
    near = np.abs(x) <= PLATEAU_PX
    overshoot = float(100.0 * max(0.0, n[near & (x > 0)].max() - 1.0))
    undershoot = float(100.0 * max(0.0, -n[near & (x < 0)].min()))
    # 10-90 % rise distance (px): another sharpness view, robust to the FFT
    i10 = np.argmax(n >= 0.1)
    i90 = np.argmax(n >= 0.9)
    rise = float(x[i90] - x[i10])

    # Lateral CA: area between highest and lowest normalised channel ESFs
    chans = [_normalise(*_esf(lin[..., c], geo)) for c in range(3)]
    stack = np.stack(chans)
    band = np.abs(x) <= PLATEAU_PX
    ca_area = float(np.sum((stack.max(axis=0) - stack.min(axis=0))[band]) / OVERSAMPLE)
    # signed R-vs-B shift via the 50 % crossing positions
    def x50(e: np.ndarray) -> float:
        k = int(np.argmax(e >= 0.5))
        return float(x[k])

    rb_shift = x50(chans[0]) - x50(chans[2])

    # Fringing: CIELAB chroma in bands on each side of the edge
    lab = srgb_to_lab(rgb)
    C = chroma(lab)
    d = geo.dist if geo.bright_positive else -geo.dist
    dark_band = (d < -0.5) & (d >= -BAND_PX)
    bright_band = (d > 0.5) & (d <= BAND_PX)
    far = np.abs(d) > PLATEAU_PX + 4

    def cstats(mask: np.ndarray) -> dict:
        v = C[mask]
        return {"mean": float(v.mean()), "p99": float(np.percentile(v, 99))}

    out = {
        "mtf50": mtf50,
        "mtf50p": mtf50p,
        "oversharpening_pct": oversharp,
        "overshoot_pct": overshoot,
        "undershoot_pct": undershoot,
        "rise_10_90_px": rise,
        "ca_area_px": ca_area,
        "ca_rb_shift_px": rb_shift,
        "fringe_dark": cstats(dark_band),
        "fringe_bright": cstats(bright_band),
        "plateau_chroma": float(C[far].mean()),
        "edge_angle_deg": float(np.degrees(np.arctan(geo.a))),
    }
    # A bright side at display white means clipping steepened the ESF: MTF
    # then reports the clip, not optical/demosaic sharpness (ISO 12233 assumes
    # a linear, unclipped edge). Flag it; gates skip MTF on such edges.
    out["bright_clipped"] = bool(np.percentile(rgb[geo.dist * (1 if geo.bright_positive else -1)
                                                   > PLATEAU_PX], 50) >= 0.995)
    out["fringe_max_mean"] = max(out["fringe_dark"]["mean"], out["fringe_bright"]["mean"])
    out["fringe_max_p99"] = max(out["fringe_dark"]["p99"], out["fringe_bright"]["p99"])
    if roi_center_from_image_center:
        out["ca_pct_center"] = 100.0 * ca_area / roi_center_from_image_center
    return out


def roi(img: np.ndarray, box: list[int], transpose: bool = False) -> np.ndarray:
    y, x, h, w = box
    r = img[y : y + h, x : x + w]
    return np.swapaxes(r, 0, 1) if transpose else r
