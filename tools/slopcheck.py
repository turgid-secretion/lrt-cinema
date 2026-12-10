"""Mechanical gate against prose/context growth. Budgets: slop-budgets.toml.

  python3 tools/slopcheck.py files                 # file/dir byte caps
  python3 tools/slopcheck.py commits BASE          # commits in BASE..HEAD
  python3 tools/slopcheck.py ratchet BASE          # budgets may only go down
  python3 tools/slopcheck.py text FILE [--max N] [--headings A,B]

Exit 1 on any violation. Works on any git repo given --budgets.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import tomllib

RAISE_TRAILER = "Budget-raise-approved:"
WIDE_TRAILER = "Wide-change:"


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def check_files(b: dict, root: Path) -> list[str]:
    errs = []
    for rel, cap in b.get("files", {}).items():
        p = root / rel
        if p.exists() and (n := p.stat().st_size) > cap:
            errs.append(f"{rel}: {n} bytes > budget {cap}")
    for rel, cap in b.get("dirs", {}).items():
        n = sum(
            f.stat().st_size
            for f in (root / rel).rglob("*")
            if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store"
        )
        if n > cap:
            errs.append(f"{rel}/: {n} bytes > budget {cap}")
    return errs


def check_commits(b: dict, root: Path, base: str) -> list[str]:
    c = {"subject_max": 72, "body_max": 1000, "files_max": 12, **b.get("commits", {})}
    errs = []
    for h in _git("rev-list", "--no-merges", f"{base}..HEAD", cwd=root).split():
        msg = _git("log", "-1", "--format=%B", h, cwd=root).strip()
        subject, _, body = msg.partition("\n")
        body = "\n".join(
            ln for ln in body.splitlines()
            if not re.match(r"^[A-Za-z-]+: ", ln)  # trailers don't count
        ).strip()
        nfiles = len(_git("show", "--name-only", "--format=", h, cwd=root).split())
        tag = f"{h[:8]} {subject[:40]!r}"
        if len(subject) > c["subject_max"]:
            errs.append(f"{tag}: subject {len(subject)} chars > {c['subject_max']}")
        if len(body) > c["body_max"]:
            errs.append(f"{tag}: body {len(body)} chars > {c['body_max']}")
        if nfiles > c["files_max"] and WIDE_TRAILER not in msg:
            errs.append(
                f"{tag}: touches {nfiles} files > {c['files_max']} "
                f"(split it, or add a '{WIDE_TRAILER} <why>' trailer)"
            )
    return errs


def check_ratchet(root: Path, base: str, budgets_rel: str) -> list[str]:
    try:
        old = tomllib.loads(_git("show", f"{base}:{budgets_rel}", cwd=root))
    except subprocess.CalledProcessError:
        return []  # budgets file is new in this range
    new = tomllib.loads((root / budgets_rel).read_text())
    raised = [
        f"{sec}.{k}: {old[sec][k]} -> {v}"
        for sec, table in new.items()
        for k, v in table.items()
        if k in old.get(sec, {}) and v > old[sec][k]
    ] + [
        f"{sec}.{k}: removed"
        for sec, table in old.items()
        for k in table
        if k not in new.get(sec, {})
    ]
    if raised and RAISE_TRAILER not in _git("log", "--format=%B", f"{base}..HEAD", cwd=root):
        return [f"budget raised without '{RAISE_TRAILER}' trailer: {r}" for r in raised]
    return []


def check_text(b: dict, path: Path, cap: int | None, headings: str | None) -> list[str]:
    text = path.read_text(encoding="utf-8")
    cap = cap or b.get("text", {}).get("max", 3000)
    errs = []
    if len(text) > cap:
        errs.append(f"{path.name}: {len(text)} chars > {cap}")
    if headings:
        allowed = {h.strip().lower() for h in headings.split(",")}
        for h in re.findall(r"^#{1,6}\s+(.+?)\s*$", text, re.M):
            if h.lower() not in allowed:
                errs.append(f"{path.name}: section '{h}' is not in the template")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--budgets", default="slop-budgets.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("files")
    for name in ("commits", "ratchet"):
        sub.add_parser(name).add_argument("base")
    t = sub.add_parser("text")
    t.add_argument("file", type=Path)
    t.add_argument("--max", type=int)
    t.add_argument("--headings")
    a = ap.parse_args(argv)

    bpath = a.root / a.budgets
    b = tomllib.loads(bpath.read_text()) if bpath.exists() else {}
    errs = {
        "files": lambda: check_files(b, a.root),
        "commits": lambda: check_commits(b, a.root, a.base),
        "ratchet": lambda: check_ratchet(a.root, a.base, a.budgets),
        "text": lambda: check_text(b, a.file, a.max, a.headings),
    }[a.cmd]()
    for e in errs:
        print(f"SLOP-BUDGET: {e}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
