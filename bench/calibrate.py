"""Owner calibration: tie each gated metric to what the owner actually sees.

    python3 -m bench.calibrate make <run_dir> [<run_dir> ...] --out <session_dir>
        Builds blind forced-choice pairs from scored runs: the same edge ROI
        (or worst full-frame tile) rendered by two different engines or
        engine variants, left/right randomised, labels hidden. Writes
        <session_dir>/session.html (self-contained; open it in a browser)
        and <session_dir>/key.json (never shown in the page).

    python3 -m bench.calibrate fit <session_dir> <answers.json>
        For each metric: how often the metric's preferred side matches the
        owner's choice, and the smallest metric difference the owner
        reliably notices. The latter becomes that metric's gate tolerance
        (replacing the JUDGMENT starting values in bench.gates).

Pairs are shown at 1:1 and 3x nearest-neighbour (no smoothing), the way
the owner flip-compares. Answers are Left / Right / Can't tell.
"""

from __future__ import annotations

import argparse
import base64
import io
import itertools
import json
import random
import re
from pathlib import Path

import numpy as np

from .edges import roi as take_roi
from .imageio import center_crop, read_render

METRICS = {  # metric -> lower is better?
    "fringe_max_mean": True,
    "fringe_max_p99": True,
    "overshoot_pct": True,
    "ca_area_px": True,
    "mtf50p": False,
}
QUESTIONS = {
    "edge": "Which edge looks better: cleaner colour AND crisper detail? "
            "If one is cleaner but softer, pick the one you would ship.",
    "tile": "Which crop looks closer to a clean, natural render?",
}


def _png(rgb: np.ndarray, scale: int) -> str:
    from PIL import Image

    a = (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)
    im = Image.fromarray(a)
    if scale > 1:
        im = im.resize((im.width * scale, im.height * scale), Image.NEAREST)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _load(run: Path, engine_slug: str, case: str, grid) -> np.ndarray:
    rgb = read_render(run / "renders" / engine_slug / f"{case}.tif").rgb
    if grid and rgb.shape[:2] != tuple(grid):
        rgb = center_crop(rgb, tuple(grid))
    return rgb


def collect(runs: list[Path]) -> list[dict]:
    """All (case, roi, engine) items with metrics, across runs."""
    items = []
    for run in runs:
        card = json.loads((run / "scorecard.json").read_text())
        for cid, c in card["cases"].items():
            for en, e in c["engines"].items():
                slug = re.sub(r"[^A-Za-z0-9._-]+", "_", en).strip("_")
                for rn, r in e.get("score", {}).get("rois", {}).items():
                    items.append({"run": str(run), "case": cid, "roi": rn, "engine": en,
                                  "slug": slug, "metrics": r["test"]})
    return items


def make(runs: list[Path], out: Path, n_pairs: int, seed: int, corpus: Path | None) -> None:
    rng = random.Random(seed)
    items = collect(runs)
    boxes = {}
    if corpus:
        cj = json.loads(corpus.read_text())
        grid = cj.get("grid")
        for c in cj["cases"]:
            for r in c.get("rois", []):
                boxes[(c["id"], r["name"])] = r["box"]
    else:
        grid = None
    groups: dict = {}
    for it in items:
        groups.setdefault((it["case"], it["roi"]), []).append(it)
    cands = []
    for key, its in groups.items():
        for a, b in itertools.combinations(its, 2):
            if a["engine"] != b["engine"]:
                cands.append((key, a, b))
    rng.shuffle(cands)
    cands = cands[:n_pairs]
    out.mkdir(parents=True, exist_ok=True)
    key_rows, html_rows = [], []
    for i, ((case, rn), a, b) in enumerate(cands):
        box = boxes.get((case, rn))
        if box is None:
            continue
        if rng.random() < 0.5:
            a, b = b, a
        imgs = []
        for it in (a, b):
            full = _load(Path(it["run"]), it["slug"], case, grid)
            imgs.append(take_roi(full, box))
        key_rows.append({"pair": i, "case": case, "roi": rn,
                         "left": {"engine": a["engine"], "metrics": a["metrics"]},
                         "right": {"engine": b["engine"], "metrics": b["metrics"]}})
        cells = "".join(
            f'<figure><img src="{_png(im, 3)}"><figcaption>{side}</figcaption></figure>'
            for im, side in zip(imgs, ("Left", "Right"), strict=False)
        )
        html_rows.append(
            f'<section><h3>Pair {i + 1}</h3><p>{QUESTIONS["edge"]}</p><div class="row">{cells}</div>'
            + "".join(
                f'<label><input type="radio" name="p{i}" value="{v}"> {t}</label>'
                for v, t in (("L", "Left"), ("R", "Right"), ("=", "Can't tell"))
            )
            + "</section>"
        )
    (out / "key.json").write_text(json.dumps(key_rows, indent=1))
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Edge calibration</title>
<style>body{{font:15px system-ui;margin:24px;background:#777;color:#111}}
section{{background:#eee;padding:12px;margin:0 0 18px;border-radius:6px}}
.row{{display:flex;gap:16px}} img{{image-rendering:pixelated;display:block}}
figure{{margin:0}} label{{margin-right:18px}} textarea{{width:100%;height:120px}}</style></head>
<body><h1>Blind edge comparison ({len(key_rows)} pairs)</h1>
<p>Each pair is the same edge rendered two ways, shown 3x with no smoothing.
Pick the one you'd ship. Labels are hidden. When done, press the button and
paste the text it shows back into the chat.</p>
{''.join(html_rows)}
<button onclick="done()">Show answers</button><textarea id="out"></textarea>
<script>function done(){{const a={{}};document.querySelectorAll('input:checked').forEach(
e=>a[e.name.slice(1)]=e.value);document.getElementById('out').value=JSON.stringify(a);}}</script>
</body></html>"""
    (out / "session.html").write_text(page)
    print(f"{len(key_rows)} pairs -> {out / 'session.html'}")


def fit(session: Path, answers_path: Path) -> dict:
    key = json.loads((session / "key.json").read_text())
    ans = json.loads(answers_path.read_text())
    res = {}
    for m, lower_better in METRICS.items():
        agree = disagree = 0
        same_d, diff_d = [], []
        for row in key:
            choice = ans.get(str(row["pair"]))
            lv, rv = row["left"]["metrics"].get(m), row["right"]["metrics"].get(m)
            if choice is None or lv is None or rv is None or not np.isfinite([lv, rv]).all():
                continue
            d = abs(lv - rv)
            if choice == "=":
                same_d.append(d)
                continue
            diff_d.append(d)
            metric_pick = "L" if ((lv < rv) == lower_better) else "R"
            if lv == rv:
                continue
            agree += metric_pick == choice
            disagree += metric_pick != choice
        n = agree + disagree
        res[m] = {
            "n_decided": n,
            "agreement": agree / n if n else None,
            "noticed_min_delta": float(np.percentile(diff_d, 25)) if diff_d else None,
            "unnoticed_p75_delta": float(np.percentile(same_d, 75)) if same_d else None,
        }
        # proposed tolerance: differences the owner could not see are noise
        res[m]["proposed_tolerance"] = res[m]["unnoticed_p75_delta"]
    (session / "fit.json").write_text(json.dumps(res, indent=1))
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Owner blind A/B calibration")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make")
    mk.add_argument("runs", nargs="+")
    mk.add_argument("--out", required=True)
    mk.add_argument("--corpus", required=True)
    mk.add_argument("--pairs", type=int, default=30)
    mk.add_argument("--seed", type=int, default=20261205)
    ft = sub.add_parser("fit")
    ft.add_argument("session")
    ft.add_argument("answers")
    a = ap.parse_args(argv)
    if a.cmd == "make":
        make([Path(r).expanduser() for r in a.runs], Path(a.out).expanduser(), a.pairs, a.seed,
             Path(a.corpus).expanduser())
    else:
        print(json.dumps(fit(Path(a.session).expanduser(), Path(a.answers).expanduser()), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
