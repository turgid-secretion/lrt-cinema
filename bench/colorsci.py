"""Colour conversions and colour-difference statistics (display sRGB in)."""

from __future__ import annotations

import numpy as np

_M_SRGB_TO_XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ]
)
_D65 = np.array([0.95047, 1.0, 1.08883])


def srgb_eotf(v: np.ndarray) -> np.ndarray:
    """IEC 61966-2-1 sRGB decode (display-encoded -> linear)."""
    v = np.asarray(v, dtype=np.float64)
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def linear_to_xyz(lin: np.ndarray) -> np.ndarray:
    return lin @ _M_SRGB_TO_XYZ.T


def xyz_to_lab(xyz: np.ndarray, white: np.ndarray = _D65) -> np.ndarray:
    t = xyz / white
    d = 6.0 / 29.0
    f = np.where(t > d**3, np.cbrt(t), t / (3 * d * d) + 4.0 / 29.0)
    L = 116.0 * f[..., 1] - 16.0
    a = 500.0 * (f[..., 0] - f[..., 1])
    b = 200.0 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], axis=-1)


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    return xyz_to_lab(linear_to_xyz(srgb_eotf(rgb)))


def luma_linear(rgb: np.ndarray) -> np.ndarray:
    """Linear-light Rec.709 luminance from display sRGB."""
    lin = srgb_eotf(rgb)
    return lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722


def chroma(lab: np.ndarray) -> np.ndarray:
    return np.hypot(lab[..., 1], lab[..., 2])


def delta_e2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """CIEDE2000 (kL=kC=kH=1), vectorised, per Sharma, Wu & Dalal (2005).

    Verified against their published 34-pair test set in
    tests/test_bench_metrics.py.
    """
    L1, a1, b1 = np.moveaxis(np.asarray(lab1, np.float64), -1, 0)
    L2, a2, b2 = np.moveaxis(np.asarray(lab2, np.float64), -1, 0)
    C1 = np.hypot(a1, b1)
    C2 = np.hypot(a2, b2)
    Cb = (C1 + C2) / 2.0
    G = 0.5 * (1 - np.sqrt(Cb**7 / (Cb**7 + 25.0**7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0
    h1p = np.where((a1p == 0) & (b1 == 0), 0.0, h1p)
    h2p = np.where((a2p == 0) & (b2 == 0), 0.0, h2p)
    dLp = L2 - L1
    dCp = C2p - C1p
    zero = (C1p * C2p) == 0
    dh = h2p - h1p
    dh = np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh))
    dh = np.where(zero, 0.0, dh)
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dh) / 2.0)
    Lbp = (L1 + L2) / 2.0
    Cbp = (C1p + C2p) / 2.0
    hsum = h1p + h2p
    hbp = np.where(
        zero,
        hsum,
        np.where(
            np.abs(h1p - h2p) <= 180,
            hsum / 2.0,
            np.where(hsum < 360, (hsum + 360) / 2.0, (hsum - 360) / 2.0),
        ),
    )
    T = (
        1
        - 0.17 * np.cos(np.radians(hbp - 30))
        + 0.24 * np.cos(np.radians(2 * hbp))
        + 0.32 * np.cos(np.radians(3 * hbp + 6))
        - 0.20 * np.cos(np.radians(4 * hbp - 63))
    )
    dtheta = 30 * np.exp(-(((hbp - 275) / 25.0) ** 2))
    Rc = 2 * np.sqrt(Cbp**7 / (Cbp**7 + 25.0**7))
    Sl = 1 + 0.015 * (Lbp - 50) ** 2 / np.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -np.sin(np.radians(2 * dtheta)) * Rc
    return np.sqrt(
        (dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2 + Rt * (dCp / Sc) * (dHp / Sh)
    )


def block_mean(a: np.ndarray, k: int) -> np.ndarray:
    """k x k box downsample (the round-2 / bake-off convention, k=4)."""
    if k <= 1:
        return a
    H, W = (a.shape[0] // k) * k, (a.shape[1] // k) * k
    a = a[:H, :W]
    return a.reshape(H // k, k, W // k, k, *a.shape[2:]).mean(axis=(1, 3))


def stats(x: np.ndarray) -> dict:
    x = np.asarray(x, np.float64).ravel()
    return {
        "mean": float(x.mean()),
        "p50": float(np.percentile(x, 50)),
        "p95": float(np.percentile(x, 95)),
        "p99": float(np.percentile(x, 99)),
        "max": float(x.max()),
    }


def compare_full(test_rgb: np.ndarray, ref_rgb: np.ndarray, block: int = 4, tile: int = 64) -> dict:
    """Family C/J full-frame comparison.

    Block-mean in LINEAR light (the bake-off method: 4x block mean, sRGB
    EOTF, Lab D65), then ΔE2000 stats, |ΔL*| and |ΔC*| split, and the worst
    tiles (in source-pixel coordinates) so a reviewer can crop them.
    """
    lt = block_mean(srgb_eotf(test_rgb), block)
    lr = block_mean(srgb_eotf(ref_rgb), block)
    lab_t = xyz_to_lab(linear_to_xyz(lt))
    lab_r = xyz_to_lab(linear_to_xyz(lr))
    de = delta_e2000(lab_r, lab_t)
    dL = np.abs(lab_t[..., 0] - lab_r[..., 0])
    dC = np.abs(chroma(lab_t) - chroma(lab_r))
    out = {"de": stats(de), "dL_mean": float(dL.mean()), "dC_mean": float(dC.mean())}
    tb = max(1, tile // block)
    tiles = block_mean(de[..., None], tb)[..., 0]
    order = np.argsort(tiles.ravel())[::-1][:5]
    out["worst_tiles"] = [
        {
            "y": int(i // tiles.shape[1]) * tile,
            "x": int(i % tiles.shape[1]) * tile,
            "size": tile,
            "de_mean": float(tiles.ravel()[i]),
        }
        for i in order
    ]
    return out
