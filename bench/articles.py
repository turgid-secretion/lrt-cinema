"""Edge-quality test articles (family A) + the corpus file that scores them.

New articles, built the same way as tools/test_articles (analytic scene ->
x AsShotNeutral -> Bayer-sampled onto the real D750 grid -> sensor clipping
at WhiteLevel), so every engine reads a genuine D750 DNG:

  clipedge_090/100/150/400   neutral bright plate at 0.9 / 1.0 / 1.5 / 4.0 x
                             the GREEN clip level (1.0 = G sites just clip;
                             with the gym AsShotNeutral [0.5, 1, 0.776] a
                             neutral 1.5 also clips B, 4.0 clips all three),
                             between two 5-deg slanted edges; three bands
                             whose dark side sits 3 / 5 / 8 stops lower.
                             Truth chroma is ZERO everywhere -> any chroma
                             at the edge is invented (the fringing the owner
                             saw at clipped edges), and the same edge gives
                             MTF50P (the sharpness it may cost).
  clipedge_ca_150            clipedge_150 plus lateral CA (R magnified,
                             B shrunk about the frame centre), the real-lens
                             case: CA + demosaic + clipping together.
  slantededge_ca             sub-clip (0.7) version of the CA article.
  edge_035                   sub-clip, no CA: the clean sharpness reading
                             (clipped edges invalidate MTF; see edges.py).

The scene is optically blurred before sampling (Gaussian PSF, sigma
``blur_px``; a printed chart is never infinitely sharp), computed
analytically with erf so there is no resampling error.

Run on the Mac (needs ~/lrt-cinema-fixtures/DSC_4053_uncomp.dng + dnglab):
    python3 -m bench.articles build          # writes DNGs + corpus JSON
    python3 -m bench.articles corpus         # corpus JSON only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from scipy.special import erf

from .engines import FIXTURES

REPO = Path(__file__).resolve().parents[1]
ART = FIXTURES / "test-articles"
OUT_GRID = (4016, 6016)  # Lightroom's output grid for the D750 (bake-off, verified)

EDGE_X = (0.12, 0.88)  # edge positions as fractions of width (near the sides: max CA)
BAND_STOPS = (3.0, 5.0, 8.0)
ANGLE_DEG = 5.0
ROI_H, ROI_W = 320, 112

NEW_ARTICLES: dict[str, dict] = {
    "clipedge_090": {"field": "edgebands", "hi": 0.9, "ca": 0.0, "blur_px": 0.6},
    "clipedge_100": {"field": "edgebands", "hi": 1.0, "ca": 0.0, "blur_px": 0.6},
    "clipedge_150": {"field": "edgebands", "hi": 1.5, "ca": 0.0, "blur_px": 0.6},
    "clipedge_400": {"field": "edgebands", "hi": 4.0, "ca": 0.0, "blur_px": 0.6},
    "clipedge_ca_150": {"field": "edgebands", "hi": 1.5, "ca": 4.0e-4, "blur_px": 0.6},
    "slantededge_ca": {"field": "edgebands", "hi": 0.7, "ca": 4.0e-4, "blur_px": 0.6},
    # Sharpness reference: well below display white, no CA. The clip-edge
    # articles saturate the display, which invalidates MTF there (first Mac
    # run 2026-12-05: clipedge MTF50P up to 0.69 c/p, above Nyquist).
    "edge_035": {"field": "edgebands", "hi": 0.35, "ca": 0.0, "blur_px": 0.6},
}

# Develop settings every engine AND Lightroom must use for the articles:
# camera profile pinned, everything that could touch edges off. Lightroom does
# not reliably read sidecar XMPs for DNGs, so on the LR side these are applied
# as an import develop preset and VERIFIED afterwards from the crs: block LR
# embeds in each exported TIFF (bench.lr_refs).
NEUTRAL_SETTINGS = {
    "ProcessVersion": "15.4",
    "WhiteBalance": "As Shot",
    "CameraProfile": "Camera Standard",
    "Sharpness": "0",
    "LuminanceSmoothing": "0",
    "ColorNoiseReduction": "0",
    "LensProfileEnable": "0",
    "AutoLateralCA": "0",
    "Exposure2012": "0",
    "Contrast2012": "0",
    "Highlights2012": "0",
    "Shadows2012": "0",
    "Whites2012": "0",
    "Blacks2012": "0",
    "Texture": "0",
    "Clarity2012": "0",
    "Dehaze": "0",
    "Vibrance": "0",
    "Saturation": "0",
    "ToneCurveName2012": "Linear",
}


# Production capture sharpening (the DSC_4053 XMP: Sharpness 25, radius 1.0,
# detail 25). The owner's sharpness observation was on production renders;
# with Sharpness 0 the articles measure demosaic sharpness only.
SHARPEN25_SETTINGS = {
    **NEUTRAL_SETTINGS,
    "Sharpness": "25",
    "SharpenRadius": "1.0",
    "SharpenDetail": "25",
    "SharpenEdgeMasking": "0",
}


def neutral_xmp(settings: dict | None = None) -> str:
    settings = settings or NEUTRAL_SETTINGS
    attrs = "\n".join(f'   crs:{k}="{v}"' for k, v in settings.items())
    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '  <rdf:Description rdf:about=""\n'
        '   xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"\n'
        '   crs:HasSettings="True"\n'
        f"{attrs}/>\n"
        " </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )


def _phi(d: np.ndarray, sigma: float) -> np.ndarray:
    return 0.5 * (1.0 + erf(d / (sigma * np.sqrt(2.0))))


def band_bounds(h: int) -> list[tuple[int, int]]:
    n = len(BAND_STOPS)
    return [(int(i * h / n), int((i + 1) * h / n)) for i in range(n)]


def edge_x(frac: float, w: int, y: np.ndarray, yc: float) -> np.ndarray:
    return frac * w + (y - yc) * np.tan(np.deg2rad(ANGLE_DEG))


def field_edgebands(spec: dict, h: int, w: int) -> np.ndarray:
    """Balanced-space scene (H, W, 3): bright plate between two slanted edges,
    dark outside, dark level per horizontal band; optional lateral CA."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    hi = spec["hi"]
    cos = np.cos(np.deg2rad(ANGLE_DEG))
    out = np.empty((h, w, 3), np.float32)
    k = spec.get("ca", 0.0)
    for c, kc in enumerate((k, 0.0, -k)):  # R magnified, B shrunk
        ys = cy + (yy - cy) / (1.0 + kc)
        xs = cx + (xx - cx) / (1.0 + kc)
        v = np.zeros((h, w))
        for (y0, y1), stops in zip(band_bounds(h), BAND_STOPS, strict=False):
            yc = (y0 + y1 - 1) / 2.0
            lo = hi * 2.0 ** (-stops)
            d0 = (xs - edge_x(EDGE_X[0], w, ys, yc)) * cos
            d1 = (xs - edge_x(EDGE_X[1], w, ys, yc)) * cos
            inside = _phi(d0, spec["blur_px"]) * _phi(-d1, spec["blur_px"])
            vb = lo + (hi - lo) * inside
            m = (yy >= y0) & (yy < y1)
            v[m] = vb[m]
        out[..., c] = v
    return out


def rois_for(raw_hw: tuple[int, int], out_hw: tuple[int, int] = OUT_GRID) -> list[dict]:
    """Edge ROIs in OUTPUT (Lightroom-grid) coordinates, assuming the engine
    output is the centred crop of the raw grid (the registration check in
    bench.run catches it if not)."""
    h, w = raw_hw
    oy, ox = (h - out_hw[0]) // 2, (w - out_hw[1]) // 2
    cy, cx = (out_hw[0] - 1) / 2.0, (out_hw[1] - 1) / 2.0
    rois = []
    for b, ((y0, y1), stops) in enumerate(zip(band_bounds(h), BAND_STOPS, strict=False)):
        yc = (y0 + y1 - 1) / 2.0
        for side, frac in zip(("L", "R"), EDGE_X, strict=False):
            xe = float(edge_x(frac, w, np.array(yc), yc))
            by = int(round(yc - oy - ROI_H / 2))
            bx = int(round(xe - ox - ROI_W / 2))
            rcy, rcx = by + ROI_H / 2, bx + ROI_W / 2
            rois.append({
                "name": f"b{b}_{side}_{int(stops)}st",
                "box": [by, bx, ROI_H, ROI_W],
                "dark_stops": stops,
                "dist_from_center_px": float(np.hypot(rcy - cy, rcx - cx)),
            })
    return rois


def slantededge_rois(raw_hw: tuple[int, int], out_hw: tuple[int, int] = OUT_GRID) -> list[dict]:
    """ROIs on the existing tools/test_articles 'slantededge' (one edge through
    the frame centre at 5 deg)."""
    h, w = raw_hw
    oy, ox = (h - out_hw[0]) // 2, (w - out_hw[1]) // 2
    tan = np.tan(np.deg2rad(5.0))
    rois = []
    for i, dy in enumerate((-1200, 0, 1200)):
        y = h / 2.0 + dy
        xe = w / 2.0 - dy * tan  # d = (x-w/2)cos + (y-h/2)sin = 0
        rois.append({
            "name": f"c{i}",
            "box": [int(round(y - oy - ROI_H / 2)), int(round(xe - ox - ROI_W / 2)), ROI_H, ROI_W],
            "dist_from_center_px": float(abs(dy)),
        })
    return rois


def build_corpus(raw_hw: tuple[int, int]) -> dict:
    xmp = "test-articles/bench_neutral.xmp"
    cases = []
    for name, spec in NEW_ARTICLES.items():
        cases.append({
            "id": name, "raw": f"test-articles/{name}.dng", "xmp": xmp,
            "family": "edge", "truth_neutral": spec["ca"] == 0.0,
            "spec": spec, "rois": rois_for(raw_hw),
        })
    # Same articles with production sharpening; LR reference = the same DNGs
    # exported with the sharpen-25 preset into lr-bench-v1-sharp25/.
    for name, spec in NEW_ARTICLES.items():
        cases.append({
            "id": f"{name}__sharp25", "raw": f"test-articles/{name}.dng",
            "xmp": "test-articles/bench_sharpen25.xmp",
            "ref": f"test-articles/lr-bench-v1-sharp25/{name}.tif",
            "family": "edge", "truth_neutral": spec["ca"] == 0.0,
            "spec": spec, "rois": rois_for(raw_hw),
        })
    cases.append({
        "id": "slantededge", "raw": "test-articles/slantededge.dng", "xmp": xmp,
        "family": "edge", "truth_neutral": True, "rois": slantededge_rois(raw_hw),
    })
    return {
        "name": "edge-articles-v1",
        "grid": list(OUT_GRID),
        "raw_grid": list(raw_hw),
        "reference": "test-articles/lr-bench-v1",
        "cases": cases,
    }


def _layout():
    sys.path.insert(0, str(REPO))
    from tests.synthetic_dng import ensure_uncompressed_clone, read_raw_layout

    src, unc = FIXTURES / "DSC_4053.dng", FIXTURES / "DSC_4053_uncomp.dng"
    if not ensure_uncompressed_clone(src, unc):
        raise SystemExit("dnglab / uncompressed clone unavailable")
    return unc, read_raw_layout(unc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", choices=["build", "corpus"])
    ap.add_argument("--only", nargs="*", help="article names to build")
    a = ap.parse_args(argv)
    unc, layout = _layout()
    raw_hw = (layout.height, layout.width)
    ART.mkdir(parents=True, exist_ok=True)
    (ART / "bench_neutral.xmp").write_text(neutral_xmp())
    (ART / "bench_sharpen25.xmp").write_text(neutral_xmp(SHARPEN25_SETTINGS))
    if a.what == "build":
        import rawpy

        sys.path.insert(0, str(REPO / "tools/test_articles"))
        from make_articles import mosaic_from_scene

        from tests.synthetic_dng import write_synthetic_dng

        with rawpy.imread(str(unc)) as r:
            wb = np.array(r.camera_whitebalance[:3], np.float32)
        asn = (1.0 / wb) / (1.0 / wb)[1]
        for name, spec in NEW_ARTICLES.items():
            if a.only and name not in a.only:
                continue
            scene = field_edgebands(spec, layout.height, layout.width)
            cfa = mosaic_from_scene(scene, asn.astype(np.float32), layout)
            write_synthetic_dng(unc, ART / f"{name}.dng", cfa, layout)
            clip = float((scene * asn >= 1.0).any(axis=-1).mean())
            print(f"{name}: clipped px {clip * 100:.1f}%")
    corpus = build_corpus(raw_hw)
    dst = ART / "bench_corpus_edge_v1.json"
    dst.write_text(json.dumps(corpus, indent=1))
    print(f"corpus -> {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
