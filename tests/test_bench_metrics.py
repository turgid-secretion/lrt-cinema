"""Analytic checks for the engine-agnostic battery's metrics (bench/).

Every expected value here is derived from construction, not from a past run:
a Gaussian-blurred step has MTF exp(-2 pi^2 s^2 f^2); two channels shifted by
d px enclose an area of d px; a neutral edge has zero chroma.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy.special import erf

from bench import colorsci, edges


def _encode(lin: np.ndarray) -> np.ndarray:
    lin = np.clip(lin, 0, 1)
    return np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * lin ** (1 / 2.4) - 0.055)


def _edge(h=200, w=96, sigma=1.0, angle_deg=5.0, lo=0.05, hi=0.6, shifts=(0.0, 0.0, 0.0)):
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    th = np.deg2rad(angle_deg)
    out = np.empty((h, w, 3))
    for c, s in enumerate(shifts):
        d = (xx - w / 2 - s) * np.cos(th) - (yy - h / 2) * np.sin(th)
        out[..., c] = lo + (hi - lo) * 0.5 * (1 + erf(d / (sigma * np.sqrt(2))))
    return _encode(out)


# Sharma, Wu & Dalal (2005) CIEDE2000 test pairs (subset).
SHARMA = [
    ((50.0, 2.6772, -79.7751), (50.0, 0.0, -82.7485), 2.0425),
    ((50.0, 3.1571, -77.2803), (50.0, 0.0, -82.7485), 2.8615),
    ((50.0, 2.8361, -74.0200), (50.0, 0.0, -82.7485), 3.4412),
    ((50.0, 0.0, 0.0), (50.0, -1.0, 2.0), 2.3669),
    ((50.0, 2.5, 0.0), (73.0, 25.0, -18.0), 27.1492),
    ((50.0, 2.5, 0.0), (61.0, -5.0, 29.0), 22.8977),
    ((50.0, 2.5, 0.0), (56.0, -27.0, -3.0), 31.9030),
    ((50.0, 2.5, 0.0), (58.0, 24.0, 15.0), 19.4535),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize("lab1,lab2,expected", SHARMA)
def test_ciede2000_sharma_pairs(lab1, lab2, expected):
    got = colorsci.delta_e2000(np.array(lab1), np.array(lab2))
    assert got == pytest.approx(expected, abs=1e-4)


def test_ciede2000_matches_colour_science_on_random_pairs():
    colour = pytest.importorskip("colour")
    rng = np.random.default_rng(7)
    a = np.column_stack([rng.uniform(0, 100, 500), rng.uniform(-80, 80, (500, 2))])
    b = a + rng.normal(0, 6, a.shape)
    ref = colour.delta_E(a, b, method="CIE 2000")
    np.testing.assert_allclose(colorsci.delta_e2000(a, b), ref, atol=1e-6)


@pytest.mark.parametrize("sigma", [0.7, 1.0, 1.5])
def test_mtf50_of_gaussian_edge(sigma):
    m = edges.edge_metrics(_edge(sigma=sigma))
    expected = np.sqrt(np.log(2) / 2) / (np.pi * sigma)
    assert m["mtf50"] == pytest.approx(expected, rel=0.05)
    # unsharpened Gaussian: MTF peak is at DC, so MTF50P == MTF50
    assert m["mtf50p"] == pytest.approx(m["mtf50"], rel=0.02)
    assert m["overshoot_pct"] < 1.0 and m["undershoot_pct"] < 1.0
    assert m["edge_angle_deg"] == pytest.approx(5.0, abs=0.3)


def test_sharpened_edge_reports_overshoot_and_oversharpening():
    from scipy.ndimage import gaussian_filter

    base = colorsci.srgb_eotf(_edge(sigma=1.2))
    sharp = base + 1.0 * (base - gaussian_filter(base, sigma=(0, 2.0, 0)))
    m0 = edges.edge_metrics(_encode(base))
    m1 = edges.edge_metrics(_encode(sharp))
    assert m1["overshoot_pct"] > 5.0 and m1["undershoot_pct"] > 5.0
    assert m1["mtf50p"] > m0["mtf50p"]
    assert m1["oversharpening_pct"] > m0["oversharpening_pct"] + 10.0


@pytest.mark.parametrize("shift", [0.5, 1.0, 2.0])
def test_ca_area_equals_channel_separation(shift):
    m = edges.edge_metrics(_edge(sigma=0.8, shifts=(shift, 0.0, -shift)))
    assert m["ca_area_px"] == pytest.approx(2 * shift, rel=0.1)
    assert m["ca_rb_shift_px"] == pytest.approx(2 * shift * np.cos(np.deg2rad(5)), abs=0.3)


def test_neutral_edge_has_no_fringe_and_ca_edge_does():
    clean = edges.edge_metrics(_edge(sigma=0.8))
    assert clean["fringe_max_mean"] < 0.5 and clean["ca_area_px"] < 0.05
    ca = edges.edge_metrics(_edge(sigma=0.8, shifts=(1.0, 0.0, -1.0)))
    assert ca["fringe_max_mean"] > 3.0


def test_mirrored_edge_gives_same_metrics():
    e = _edge(sigma=1.0)
    a = edges.edge_metrics(e)
    b = edges.edge_metrics(e[:, ::-1])
    assert b["mtf50"] == pytest.approx(a["mtf50"], rel=0.02)
    assert b["fringe_max_mean"] == pytest.approx(a["fringe_max_mean"], abs=0.2)


def test_compare_full_identical_is_zero_and_worst_tile_found():
    rng = np.random.default_rng(1)
    ref = rng.uniform(0.1, 0.9, (256, 256, 3))
    out = colorsci.compare_full(ref, ref)
    assert out["de"]["max"] == 0.0
    bad = ref.copy()
    bad[128:192, 64:128, 0] = np.clip(bad[128:192, 64:128, 0] + 0.2, 0, 1)
    out = colorsci.compare_full(bad, ref)
    assert out["worst_tiles"][0]["y"] == 128 and out["worst_tiles"][0]["x"] == 64
