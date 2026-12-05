"""Reproducible Lightroom references: verify, fingerprint, and floor them.

Lightroom is the truth source, so its exports are treated like a build
artifact: every reference folder gets a manifest that records what made it
and proves the develop settings were the intended ones.

    python3 -m bench.lr_refs verify <dir> --expect articles
        Reads the crs: develop settings Lightroom embeds in each exported
        TIFF (XMP tag 700; export with metadata "All"), checks them against
        the pinned settings, and writes <dir>/manifest.json with the LR
        version, file hashes and any mismatches. Exits 1 on a mismatch.

    python3 -m bench.lr_refs floor <dirA> <dirB>
        Same files exported twice. Measures Lightroom's own run-to-run
        difference (byte-identical? max pixel diff? ΔE stats? edge metric
        spread?) and stores it as the "floor" in <dirA>/manifest.json.
        Parity thresholds are applied ON TOP of this floor.

Why the verify step exists: the June 2026 article anchors (lr-anchors/)
were exported with Lightroom's defaults, not pinned settings; their
embedded crs: block shows CameraProfile "Adobe Standard", Sharpness 40 and
ColorNoiseReduction 25 (checked 2026-12-05). Lightroom also does not
reliably read sidecar XMPs for DNG files (Adobe community thread 968656), so
settings must be applied as an import preset and then verified here.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

import numpy as np

from .articles import NEUTRAL_SETTINGS, SHARPEN25_SETTINGS
from .colorsci import compare_full
from .imageio import read_render, sha256

EXPECT = {"articles": NEUTRAL_SETTINGS, "articles-sharp25": SHARPEN25_SETTINGS}
# Settings whose value LR may legitimately rewrite on export (version stamps)
IGNORE = {"ProcessVersion"}


def embedded_crs(path: Path) -> dict:
    import tifffile

    with tifffile.TiffFile(path) as tf:
        tag = tf.pages[0].tags.get(700)
        if tag is None:
            return {}
        v = tag.value
        s = v.decode("utf-8", errors="ignore") if isinstance(v, bytes | bytearray) else str(v)
    out = {}
    for k, val in re.findall(r'crs:([A-Za-z0-9]+)="([^"]*)"', s):
        out.setdefault(k, val)
    return out


def _num_equal(a: str, b: str) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-6
    except ValueError:
        return a.strip() == b.strip()


def verify(folder: Path, expect: dict) -> dict:
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".tif", ".tiff"))
    entries, mismatches, versions = {}, {}, set()
    for p in files:
        crs = embedded_crs(p)
        r = read_render(p)
        versions.add(r.software)
        bad = {
            k: {"expected": v, "found": crs.get(k)}
            for k, v in expect.items()
            if k not in IGNORE and (crs.get(k) is None or not _num_equal(crs[k], v))
        }
        if bad:
            mismatches[p.stem] = bad
        entries[p.stem] = {
            "sha256": sha256(p),
            "software": r.software,
            "camera_raw_version": crs.get("Version"),
            "process_version": crs.get("ProcessVersion"),
            "shape": list(r.rgb.shape[:2]),
            "dtype": r.dtype,
            "icc": r.has_icc,
        }
    return {
        "verified": dt.datetime.now().isoformat(timespec="seconds"),
        "lightroom": sorted(v for v in versions if v),
        "expected_settings": expect,
        "files": entries,
        "mismatches": mismatches,
    }


def floor(a: Path, b: Path) -> dict:
    out = {"pairs": {}}
    de_p95, de_mean = [], []
    for pa in sorted(a.glob("*.tif")):
        pb = b / pa.name
        if not pb.exists():
            continue
        ra, rb = read_render(pa), read_render(pb)
        same_bytes = sha256(pa) == sha256(pb)
        diff = float(np.abs(ra.rgb - rb.rgb).max()) if ra.rgb.shape == rb.rgb.shape else None
        full = compare_full(ra.rgb, rb.rgb) if diff else None
        out["pairs"][pa.stem] = {"byte_identical": same_bytes, "max_abs_diff": diff,
                                 "de": full["de"] if full else None}
        if full:
            de_p95.append(full["de"]["p95"])
            de_mean.append(full["de"]["mean"])
    out["floor"] = {
        "de.p95": max(de_p95) if de_p95 else 0.0,
        "de.mean": max(de_mean) if de_mean else 0.0,
    }
    out["deterministic"] = all(v["byte_identical"] for v in out["pairs"].values())
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lightroom reference manifests")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("folder")
    v.add_argument("--expect", choices=sorted(EXPECT), default=None,
                   help="pinned settings to require (omit for probes/production, whose "
                        "settings live in each case's XMP)")
    f = sub.add_parser("floor")
    f.add_argument("a")
    f.add_argument("b")
    a = ap.parse_args(argv)
    if a.cmd == "verify":
        folder = Path(a.folder).expanduser()
        man = verify(folder, EXPECT.get(a.expect, {}))
        old = folder / "manifest.json"
        if old.exists():  # keep a previously measured floor
            prev = json.loads(old.read_text())
            for k in ("floor", "floor_detail"):
                if k in prev:
                    man[k] = prev[k]
        old.write_text(json.dumps(man, indent=1))
        n = len(man["mismatches"])
        print(f"{len(man['files'])} files, LR {man['lightroom']}, {n} with setting mismatches")
        for stem, bad in man["mismatches"].items():
            print(f"  {stem}: {bad}")
        return 1 if n else 0
    fa, fb = Path(a.a).expanduser(), Path(a.b).expanduser()
    res = floor(fa, fb)
    man_p = fa / "manifest.json"
    man = json.loads(man_p.read_text()) if man_p.exists() else {}
    man["floor"] = res["floor"]
    man["floor_detail"] = {"deterministic": res["deterministic"], "pairs": res["pairs"],
                           "measured": dt.datetime.now().isoformat(timespec="seconds")}
    man_p.write_text(json.dumps(man, indent=1))
    print(json.dumps({"deterministic": res["deterministic"], "floor": res["floor"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
