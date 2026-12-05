"""Run the battery: render every case through every engine, score, gate.

    python3 -m bench.run --corpus ~/lrt-cinema-fixtures/test-articles/bench_corpus_edge_v1.json \
        --engines rawmakase lrt-cinema darktable

Paths in a corpus are relative to the fixtures root ($LRT_CINEMA_FIXTURES,
default ~/lrt-cinema-fixtures). Output: <out>/scorecard.json (the record)
and <out>/scorecard.md (generated from it, never hand-edited). Renders are
cached under <out>/renders/<engine>/ and reused only when the engine version
string is unchanged (--fresh forces a re-render).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

import numpy as np

from . import gates
from .colorsci import compare_full
from .edges import edge_metrics, roi
from .engines import FIXTURES, EngineError, make_engine
from .imageio import contract_report, read_render, registration_shift, sha256, to_common_grid

# Bulky outputs go to the external drive when it is mounted (the Mac's
# internal disk is nearly full; owner 2026-12-05). Override with BENCH_OUT.
_SANDISK = Path("/Volumes/SanDisk Extreme Pro 55AF Media")
BENCH_OUT = Path(os.environ.get("BENCH_OUT", "")) if os.environ.get("BENCH_OUT") else (
    _SANDISK / "lrt-cinema-bench" / "runs" if _SANDISK.exists() else FIXTURES / "bench-runs"
)


def _resolve(p: str | None) -> Path | None:
    if p is None:
        return None
    q = Path(p).expanduser()
    return q if q.is_absolute() else FIXTURES / q


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")


def score_case(case: dict, rgb: np.ndarray, ref_rgb: np.ndarray | None) -> dict:
    fam = case["family"]
    out: dict = {}
    if fam == "edge":
        per = {}
        for r in case["rois"]:
            box = r["box"]
            m = edge_metrics(roi(rgb, box), roi_center_from_image_center=r.get("dist_from_center_px"))
            entry = {"test": m}
            if ref_rgb is not None:
                mr = edge_metrics(roi(ref_rgb, box), roi_center_from_image_center=r.get("dist_from_center_px"))
                entry["ref"] = mr
                entry["parity"] = gates.parity(m, mr, gates.EDGE_GATES)
            per[r["name"]] = entry
        out["rois"] = per
    elif fam == "full" and ref_rgb is not None:
        out["vs_ref"] = compare_full(rgb, ref_rgb)
    return out


def run(args: argparse.Namespace) -> dict:
    corpus = json.loads(Path(args.corpus).expanduser().read_text())
    out_dir = Path(args.out).expanduser() if args.out else (
        BENCH_OUT / f"{dt.date.today().isoformat()}-{corpus['name']}"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_root = _resolve(args.ref_dir or corpus.get("reference"))
    floor = {}
    if ref_root and (ref_root / "manifest.json").exists():
        floor = json.loads((ref_root / "manifest.json").read_text()).get("floor", {})
    engines = [make_engine(s) for s in args.engines]
    card = {
        "corpus": corpus["name"],
        "corpus_sha256": sha256(Path(args.corpus).expanduser()),
        "date": dt.datetime.now().isoformat(timespec="seconds"),
        "reference": str(ref_root) if ref_root else None,
        "engines": {},
        "cases": {},
    }
    for eng in engines:
        if not eng.available():
            card["engines"][eng.name] = {"available": False}
            print(f"[skip] {eng.name}: not available")
            continue
        card["engines"][eng.name] = {"available": True, "version": eng.version()}

    cases = [c for c in corpus["cases"] if not args.cases or c["id"] in args.cases]
    for case in cases:
        raw, xmp = _resolve(case["raw"]), _resolve(case.get("xmp"))
        if case.get("ref"):
            ref_path = _resolve(case["ref"])
        else:
            ref_path = (ref_root / f"{case['id']}.tif") if ref_root else None
        ref_rgb = None
        crec: dict = {"raw": case["raw"], "engines": {}}
        if ref_path and ref_path.exists():
            ref = read_render(ref_path)
            ref_rgb = ref.rgb
            crec["reference"] = {"path": str(ref_path), "software": ref.software,
                                 "contract": contract_report(ref)}
            if args.score_reference:
                crec["reference"]["score"] = score_case(case, ref_rgb, None)
        for eng in engines:
            if not card["engines"][eng.name]["available"]:
                continue
            if case.get("xmp") and not eng.supports_lr_xmp and case.get("needs_lr_xmp", False):
                continue
            dst = out_dir / "renders" / _slug(eng.name) / f"{case['id']}.tif"
            prov_path = dst.with_suffix(".json")
            version = card["engines"][eng.name]["version"]
            erec: dict = {}
            try:
                cached = (
                    not args.fresh and args.keep_renders and dst.exists() and prov_path.exists()
                    and json.loads(prov_path.read_text()).get("version") == version
                )
                if cached:
                    prov = json.loads(prov_path.read_text())
                else:
                    use_xmp = xmp if eng.supports_lr_xmp else None
                    prov = eng.render(raw, use_xmp, dst)
                    prov["output_sha256"] = sha256(dst)
                    prov_path.write_text(json.dumps(prov, indent=1))
                erec["provenance"] = prov
                if args.repeat:
                    # run-to-run noise: render again and compare (sets the
                    # regression tolerance floor; byte-identical = deterministic)
                    dst2 = dst.with_name(dst.stem + ".rerun.tif")
                    eng.render(raw, xmp if eng.supports_lr_xmp else None, dst2)
                    a, b = read_render(dst).rgb, read_render(dst2).rgb
                    erec["rerun"] = {
                        "byte_identical": sha256(dst) == sha256(dst2),
                        "max_abs_diff_16bit": float(np.abs(a - b).max() * 65535),
                    }
                    dst2.unlink()
                rend = read_render(dst)
                erec["contract"] = contract_report(
                    rend, tuple(corpus["grid"]) if "grid" in corpus else None
                )
                rgb = rend.rgb
                if "grid" in corpus and rgb.shape[:2] != tuple(corpus["grid"]):
                    rgb = to_common_grid(rgb, np.empty((*corpus["grid"], 3)))
                if ref_rgb is not None:
                    shift, _ = registration_shift(rgb, ref_rgb)
                    erec["registration_shift"] = list(shift)
                erec["score"] = score_case(case, rgb, ref_rgb)
                if not args.keep_renders:
                    # renders are ~145 MB each and reproducible (engines are
                    # byte-deterministic, checked with --repeat); keep only
                    # the provenance + hash unless asked
                    dst.unlink()
            except (EngineError, ValueError, OSError) as e:
                erec["error"] = str(e)[-1500:]
                print(f"[error] {eng.name} {case['id']}: {str(e)[:200]}")
            crec["engines"][eng.name] = erec
            print(f"[done] {eng.name} {case['id']}")
        card["cases"][case["id"]] = crec

    if floor:
        card["floor"] = floor
    (out_dir / "scorecard.json").write_text(json.dumps(card, indent=1))
    (out_dir / "scorecard.md").write_text(render_markdown(card))
    print(f"scorecard -> {out_dir / 'scorecard.json'}")
    return card


def _fmt(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3f}" if abs(v) < 100 else f"{v:.0f}"
    return str(v)


def render_markdown(card: dict) -> str:
    """Generated summary table. Edge cases: one row per engine x ROI."""
    lines = [
        f"# Scorecard: {card['corpus']} ({card['date']})",
        "",
        "Generated from scorecard.json by bench.run; do not edit by hand.",
        "",
        "Engines: " + "; ".join(
            f"{k} = {v.get('version', 'n/a')}" for k, v in card["engines"].items()
        ),
        "",
    ]
    cols = ["mtf50p", "overshoot_pct", "ca_area_px", "fringe_max_mean", "fringe_max_p99"]
    edge_rows = []
    full_rows = []
    for cid, c in card["cases"].items():
        for en, e in c["engines"].items():
            s = e.get("score", {})
            if "error" in e:
                edge_rows.append(f"| {cid} | {en} | ERROR | " + " | ".join("" for _ in cols) + " |")
                continue
            for rn, r in s.get("rois", {}).items():
                t = r["test"]
                ref = r.get("ref", {})
                par = r.get("parity")
                verdict = "–" if par is None else ("PASS" if gates.all_pass(par) else
                    "FAIL: " + ", ".join(k for k, v in par.items() if not v["pass"]))
                cells = [f"{_fmt(t.get(k))} ({_fmt(ref.get(k))})" if ref else _fmt(t.get(k)) for k in cols]
                edge_rows.append(f"| {cid} | {en} | {rn} | " + " | ".join(cells) + f" | {verdict} |")
            if "vs_ref" in s:
                v = s["vs_ref"]
                full_rows.append(
                    f"| {cid} | {en} | {_fmt(v['de']['mean'])} | {_fmt(v['de']['p95'])} | "
                    f"{_fmt(v['de']['p99'])} | {_fmt(v['dL_mean'])} | {_fmt(v['dC_mean'])} |"
                )
    if edge_rows:
        lines += [
            "## Edge cases (test value, Lightroom value in brackets)",
            "",
            "| case | engine | roi | " + " | ".join(cols) + " | parity |",
            "|" + "---|" * (len(cols) + 4),
            *edge_rows,
            "",
        ]
    if full_rows:
        lines += [
            "## Full-frame vs Lightroom (ΔE2000 on 4x block means)",
            "",
            "| case | engine | ΔE mean | ΔE p95 | ΔE p99 | ΔL mean | ΔC mean |",
            "|---|---|---|---|---|---|---|",
            *full_rows,
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the image-quality battery.")
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--engines", nargs="+", default=["rawmakase", "lrt-cinema"])
    ap.add_argument("--cases", nargs="*")
    ap.add_argument("--ref-dir")
    ap.add_argument("--out")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--keep-renders", action="store_true",
                    help="keep rendered TIFFs (needed for bench.calibrate make); default deletes "
                         "each render after scoring to save disk")
    ap.add_argument("--repeat", action="store_true",
                    help="render each case twice to measure run-to-run noise")
    ap.add_argument("--score-reference", action="store_true",
                    help="also score the reference on its own (absolute edge metrics)")
    run(ap.parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
