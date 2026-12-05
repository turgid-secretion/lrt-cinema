"""Harness-level checks for bench/: gates, article geometry, calibration I/O.

No fixtures or engines needed; renders are synthesised in tmp_path.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from bench import articles, calibrate, edges, gates


def _encode(lin):
    lin = np.clip(lin, 0, 1)
    return np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * lin ** (1 / 2.4) - 0.055)


def test_gate_blocks_trading_sharpness_for_fringe():
    ref = {"mtf50p": 0.30, "fringe_max_mean": 2.0, "overshoot_pct": 3.0, "ca_area_px": 0.2}
    # cleaner edge bought with blur: fringe better, sharpness 20 % worse
    soft = {"mtf50p": 0.24, "fringe_max_mean": 0.3, "overshoot_pct": 0.0, "ca_area_px": 0.1}
    res = gates.parity(soft, ref, gates.EDGE_GATES)
    assert not gates.all_pass(res)
    assert not res["mtf50p"]["pass"] and res["fringe_max_mean"]["pass"]
    sharp_dirty = {"mtf50p": 0.33, "fringe_max_mean": 4.0, "overshoot_pct": 3.0, "ca_area_px": 0.2}
    assert not gates.all_pass(gates.parity(sharp_dirty, ref, gates.EDGE_GATES))
    both = {"mtf50p": 0.31, "fringe_max_mean": 1.0, "overshoot_pct": 2.0, "ca_area_px": 0.15}
    assert gates.all_pass(gates.parity(both, ref, gates.EDGE_GATES))


def test_unmeasurable_metric_is_not_a_failure():
    res = gates.parity({"mtf50p": float("nan")}, {"mtf50p": float("nan")}, gates.EDGE_GATES)
    assert res["mtf50p"]["pass"] and res["mtf50p"]["note"] == "unmeasurable"


def test_regression_tolerance_scales_with_noise():
    base = {"de": {"p95": 0.50}}
    worse = {"de": {"p95": 0.56}}
    assert not gates.all_pass(gates.regression(worse, base, gates.FULL_GATES))
    assert gates.all_pass(gates.regression(worse, base, gates.FULL_GATES, noise={"de.p95": 0.03}))


@pytest.mark.parametrize("ca", [0.0, 4e-4])
def test_edgebands_rois_land_on_edges(ca):
    h, w = 1344, 2400
    scene = articles.field_edgebands({"hi": 0.7, "ca": ca, "blur_px": 0.6}, h, w)
    img = _encode(scene[8:-8, 8:-8])
    expected_mtf50 = np.sqrt(np.log(2) / 2) / (np.pi * 0.6)
    for r in articles.rois_for((h, w), (h - 16, w - 16)):
        m = edges.edge_metrics(edges.roi(img, r["box"]))
        assert m["edge_angle_deg"] == pytest.approx(5.0, abs=0.3)
        assert m["mtf50"] == pytest.approx(expected_mtf50, rel=0.08)
        # lateral CA: R-B separation = 2 * ca * radius
        assert m["ca_area_px"] == pytest.approx(2 * ca * r["dist_from_center_px"], abs=0.12)


def test_clipedge_truth_is_neutral_and_crosses_clip():
    s = articles.field_edgebands(articles.NEW_ARTICLES["clipedge_150"], 600, 900)
    assert np.allclose(s[..., 0], s[..., 1]) and np.allclose(s[..., 1], s[..., 2])
    assert s.max() == pytest.approx(1.5, rel=1e-3)


def test_neutral_xmp_has_pinned_settings():
    x = articles.neutral_xmp()
    for k, v in articles.NEUTRAL_SETTINGS.items():
        assert f'crs:{k}="{v}"' in x


def test_calibration_make_and_fit(tmp_path):
    pytest.importorskip("PIL")  # optional: only the HTML session needs it
    tifffile = pytest.importorskip("tifffile")
    from scipy.special import erf

    h, w = 320, 112
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    d = (xx - w / 2) * np.cos(np.deg2rad(5)) - (yy - h / 2) * np.sin(np.deg2rad(5))
    run = tmp_path / "run"
    card = {"cases": {"e": {"engines": {}}}}
    for name, sigma in (("sharp", 0.6), ("soft", 1.6)):
        lin = 0.05 + 0.6 * 0.5 * (1 + erf(d / (sigma * np.sqrt(2))))
        rgb = (_encode(np.repeat(lin[..., None], 3, -1)) * 65535).astype(np.uint16)
        (run / "renders" / name).mkdir(parents=True)
        tifffile.imwrite(run / "renders" / name / "e.tif", rgb)
        m = edges.edge_metrics(rgb / 65535.0)
        card["cases"]["e"]["engines"][name] = {"score": {"rois": {"r0": {"test": m}}}}
    (run / "scorecard.json").write_text(json.dumps(card))
    corpus = tmp_path / "c.json"
    corpus.write_text(json.dumps({"cases": [{"id": "e", "rois": [{"name": "r0", "box": [0, 0, h, w]}]}]}))
    sess = tmp_path / "sess"
    calibrate.make([run], sess, 5, 1, corpus)
    key = json.loads((sess / "key.json").read_text())
    assert len(key) == 1 and "session.html" in {p.name for p in sess.iterdir()}
    sharp_side = "L" if key[0]["left"]["engine"] == "sharp" else "R"
    (tmp_path / "a.json").write_text(json.dumps({"0": sharp_side}))
    res = calibrate.fit(sess, tmp_path / "a.json")
    assert res["mtf50p"]["agreement"] == 1.0


def test_clipped_edge_is_flagged_and_mtf_not_gated():
    from scipy.special import erf

    h, w = 320, 112
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    d = (xx - w / 2) * np.cos(np.deg2rad(5)) - (yy - h / 2) * np.sin(np.deg2rad(5))
    lin = 0.01 + 3.0 * 0.5 * (1 + erf(d / (0.8 * np.sqrt(2))))  # bright side 3x over white
    m = edges.edge_metrics(_encode(np.repeat(lin[..., None], 3, -1)))
    assert m["bright_clipped"]
    res = gates.parity(m, {**m, "mtf50p": 10.0}, gates.EDGE_GATES)
    assert res["mtf50p"]["pass"] and "clipped" in res["mtf50p"]["note"]


def test_sharp25_cases_point_at_their_own_reference():
    c = articles.build_corpus((4032, 6032))
    sharp = [x for x in c["cases"] if x["id"].endswith("__sharp25")]
    assert len(sharp) == len(articles.NEW_ARTICLES)
    assert all("lr-bench-v1-sharp25" in x["ref"] for x in sharp)
