"""tools/slopcheck.py: budgets ratchet down, caps fire, trailers override."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("tomllib")  # stdlib from 3.11; CI runs 3.11

_SPEC = importlib.util.spec_from_file_location(
    "slopcheck", Path(__file__).resolve().parent.parent / "tools" / "slopcheck.py"
)
sc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sc)


def _repo(tmp_path: Path) -> Path:
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "slop-budgets.toml").write_text('[files]\n"A.md" = 10\n')
    (tmp_path / "A.md").write_text("short")
    git("add", ".")
    git("commit", "-qm", "init")
    return tmp_path


def _commit(root: Path, msg: str) -> None:
    subprocess.run(["git", "commit", "-qam", msg], cwd=root, check=True)


def test_repo_is_within_its_own_budgets():
    root = Path(__file__).resolve().parent.parent
    b = sc.tomllib.loads((root / "slop-budgets.toml").read_text())
    assert sc.check_files(b, root) == []


def test_file_cap_fires(tmp_path):
    root = _repo(tmp_path)
    (root / "A.md").write_text("x" * 11)
    assert sc.main(["--root", str(root), "files"]) == 1


def test_budget_raise_needs_trailer(tmp_path):
    root = _repo(tmp_path)
    (root / "slop-budgets.toml").write_text('[files]\n"A.md" = 20\n')
    _commit(root, "raise")
    assert sc.main(["--root", str(root), "ratchet", "HEAD~1"]) == 1
    (root / "A.md").write_text("short.")
    _commit(root, "raise\n\nBudget-raise-approved: https://example/msg")
    assert sc.main(["--root", str(root), "ratchet", "HEAD~2"]) == 0


def test_lowering_a_budget_passes(tmp_path):
    root = _repo(tmp_path)
    (root / "slop-budgets.toml").write_text('[files]\n"A.md" = 5\n')
    _commit(root, "lower")
    assert sc.main(["--root", str(root), "ratchet", "HEAD~1"]) == 0


def test_long_subject_fails_trailers_do_not_count(tmp_path):
    root = _repo(tmp_path)
    (root / "A.md").write_text("ok")
    _commit(root, "fix: ok\n\nCo-Authored-By: " + "x" * 2000)
    assert sc.main(["--root", str(root), "commits", "HEAD~1"]) == 0
    (root / "A.md").write_text("ok2")
    _commit(root, "x" * 80)
    assert sc.main(["--root", str(root), "commits", "HEAD~1"]) == 1


def test_text_rejects_sections_outside_template(tmp_path):
    f = tmp_path / "pr.md"
    f.write_text("## What changed\nx\n## Bonus observations\ny\n")
    assert sc.main(["text", str(f), "--headings", "What changed,Why"]) == 1
