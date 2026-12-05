"""Engine adapters: each turns (raw, xmp) into a 16-bit sRGB TIFF.

An adapter knows how to call one engine's CLI and nothing else; scoring
never sees engine internals. Add an engine by subclassing ``Engine``.

Binary discovery is by environment variable first, then PATH, then the
known fixture location on the owner's Mac:

    RAWMAKASE_BIN      rawmakase CLI (bake-off copy: rawmakase-bakeoff/bin/
                       RAWmakase.app/Contents/MacOS/rawmakase)
    LRT_CINEMA_BIN     lrt-cinema CLI (default: ``python3 -m lrt_cinema.cli``)
    DARKTABLE_CLI      darktable-cli
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

FIXTURES = Path(os.environ.get("LRT_CINEMA_FIXTURES", Path.home() / "lrt-cinema-fixtures"))


class EngineError(RuntimeError):
    pass


class Engine:
    name = "engine"
    supports_lr_xmp = True  # can apply Lightroom develop settings from XMP

    def available(self) -> bool:
        raise NotImplementedError

    def version(self) -> str:
        raise NotImplementedError

    def command(self, raw: Path, xmp: Path | None, out: Path) -> list[str]:
        raise NotImplementedError

    def env(self) -> dict:
        return dict(os.environ)

    def prepare_xmp(self, xmp: Path | None, workdir: Path) -> Path | None:
        return xmp

    def render(self, raw: Path, xmp: Path | None, out: Path, timeout: int = 900) -> dict:
        """Render and return a provenance record (command, version, seconds)."""
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f"bench-{self.name}-") as td:
            work = Path(td)
            x = self.prepare_xmp(xmp, work)
            cmd = self.command(Path(raw), x, out)
            t0 = time.perf_counter()
            p = subprocess.run(cmd, env=self.env(), capture_output=True, text=True, timeout=timeout)
            dt = time.perf_counter() - t0
            self.finish(work, out)
        if p.returncode != 0 or not out.exists():
            raise EngineError(
                f"{self.name} failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr[-2000:]}"
            )
        return {"engine": self.name, "version": self.version(), "cmd": cmd, "seconds": dt}

    def finish(self, work: Path, out: Path) -> None:
        """Hook for engines that write to a folder instead of a named file."""


def _which(env_var: str, name: str, fallback: Path | None = None) -> str | None:
    v = os.environ.get(env_var)
    if v:
        return v
    w = shutil.which(name)
    if w:
        return w
    if fallback is not None and fallback.exists():
        return str(fallback)
    return None


class Rawmakase(Engine):
    """RAWmakase (MIT, github.com/pch/rawmakase): ``render IN OUT --xmp X``.

    It exits with an error on XMP keys it does not support. ``prepare_xmp``
    drops only keys known to be refused AND only when they hold their no-op
    value; anything else fails loudly, so a silently ignored slider can't
    leak into a score. (Same rule as the 2026-12-04 bake-off.)
    """

    name = "rawmakase"
    NOOP_DROP = {
        "ChromaticAberrationB": "0",
        "ChromaticAberrationR": "0",
        "Defringe": "0",
        "LensProfileChromaticAberrationScale": "100",
        "ToneMapStrength": "0",
    }
    _BAKEOFF = FIXTURES / "rawmakase-bakeoff"

    def bin(self) -> str | None:
        return _which(
            "RAWMAKASE_BIN",
            "rawmakase",
            self._BAKEOFF / "bin/RAWmakase.app/Contents/MacOS/rawmakase",
        )

    def available(self) -> bool:
        return self.bin() is not None

    def version(self) -> str:
        p = subprocess.run([self.bin(), "--version"], capture_output=True, text=True, env=self.env())
        return (p.stdout or p.stderr).strip()

    def env(self) -> dict:
        e = dict(os.environ)
        # keep app state out of ~/Library (bake-off convention) unless overridden
        if "RAWMAKASE_DATA_DIR" not in e and (self._BAKEOFF / "data").exists():
            e["RAWMAKASE_DATA_DIR"] = str(self._BAKEOFF / "data")
            e["RAWMAKASE_CACHE_DIR"] = str(self._BAKEOFF / "cache")
            e["XDG_DATA_HOME"] = e["RAWMAKASE_DATA_DIR"]
        return e

    def prepare_xmp(self, xmp: Path | None, workdir: Path) -> Path | None:
        if xmp is None:
            return None
        t = Path(xmp).read_text()
        for k, v in self.NOOP_DROP.items():
            vals = re.findall(rf'\s+crs:{k}="([^"]*)"', t)
            bad = [x for x in vals if x != v]
            if bad:
                raise EngineError(f"{xmp}: {k}={bad} is not a no-op; rawmakase would refuse it")
            t = re.sub(rf'\s+crs:{k}="[^"]*"', "", t)
        # LR mirrors the shadow grade into SplitToningShadowHue, which rawmakase
        # reads; it refuses ColorGradeShadowHue. Drop it only when the two agree
        # (the bake-off's CALCGSH handling, made a checked rule).
        cg = re.findall(r'\s+crs:ColorGradeShadowHue="([^"]*)"', t)
        if cg:
            st = re.findall(r'\s+crs:SplitToningShadowHue="([^"]*)"', t)
            if not st or st[0] != cg[0]:
                raise EngineError(f"{xmp}: ColorGradeShadowHue={cg} not mirrored in SplitToning")
            t = re.sub(r'\s+crs:ColorGradeShadowHue="[^"]*"', "", t)
        dst = workdir / Path(xmp).name
        dst.write_text(t)
        return dst

    def command(self, raw: Path, xmp: Path | None, out: Path) -> list[str]:
        cmd = [self.bin(), "render", str(raw), str(out), "--overwrite"]
        if xmp is not None:
            cmd += ["--xmp", str(xmp)]
        return cmd


class LrtCinema(Engine):
    """lrt-cinema: folder in, ``LRT_00001.tif`` out. Run as a subprocess so the
    battery never imports engine code."""

    name = "lrt-cinema"

    def __init__(self, extra_args: list[str] | None = None, label: str | None = None):
        self.extra_args = extra_args or []
        if label:
            self.name = label

    def base(self) -> list[str]:
        v = os.environ.get("LRT_CINEMA_BIN")
        return v.split() if v else ["python3", "-m", "lrt_cinema.cli"]

    def available(self) -> bool:
        p = subprocess.run(self.base() + ["--version"], capture_output=True, text=True)
        return p.returncode == 0

    def version(self) -> str:
        p = subprocess.run(self.base() + ["--version"], capture_output=True, text=True)
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
            cwd=Path(__file__).resolve().parents[1],
        ).stdout.strip()
        return f"{p.stdout.strip()} @ {head}" + (f" {' '.join(self.extra_args)}" if self.extra_args else "")

    def render(self, raw: Path, xmp: Path | None, out: Path, timeout: int = 900) -> dict:
        with tempfile.TemporaryDirectory(prefix="bench-lrtc-") as td:
            src = Path(td) / "in"
            dst = Path(td) / "out"
            src.mkdir()
            raw = Path(raw)
            (src / raw.name).symlink_to(raw.resolve())
            if xmp is not None:
                shutil.copy(xmp, src / (raw.stem + ".xmp"))
            cmd = self.base() + [
                "render", "--input", str(src), "--output", str(dst),
                "--workers", "1", "--quiet", *self.extra_args,
            ]
            t0 = time.perf_counter()
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            dt = time.perf_counter() - t0
            tifs = sorted(dst.glob("*.tif")) if dst.exists() else []
            if p.returncode != 0 or len(tifs) != 1:
                raise EngineError(f"lrt-cinema failed ({p.returncode}): {p.stderr[-2000:]}")
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tifs[0]), out)
        return {"engine": self.name, "version": self.version(), "cmd": cmd, "seconds": dt}


class Darktable(Engine):
    """darktable-cli with its default pipeline. It cannot read Lightroom
    develop settings, so it only runs on cases without develop intent
    (synthetic articles) and is scored as an independent product anchor."""

    name = "darktable"
    supports_lr_xmp = False

    def bin(self) -> str | None:
        return _which("DARKTABLE_CLI", "darktable-cli", Path("/usr/local/bin/darktable-cli"))

    def available(self) -> bool:
        return self.bin() is not None

    def version(self) -> str:
        p = subprocess.run([self.bin(), "--version"], capture_output=True, text=True)
        return (p.stdout.splitlines() or ["?"])[0].strip()

    def command(self, raw: Path, xmp: Path | None, out: Path) -> list[str]:
        return [
            self.bin(), str(raw), str(out), "--core", "--disable-opencl",
            "--conf", "plugins/imageio/format/tiff/bpp=16",
        ]


class ReferenceDir:
    """A frozen folder of reference renders (e.g. Lightroom exports), looked
    up by case id. Not an engine: it is what engines are scored against."""

    def __init__(self, root: Path, name: str = "lightroom"):
        self.root = Path(root)
        self.name = name

    def path(self, case_id: str) -> Path | None:
        for ext in (".tif", ".tiff"):
            p = self.root / f"{case_id}{ext}"
            if p.exists():
                return p
        return None


ENGINES = {"rawmakase": Rawmakase, "lrt-cinema": LrtCinema, "darktable": Darktable}


def make_engine(spec: str) -> Engine:
    """``name`` or ``name:extra args`` (lrt-cinema only), e.g.
    ``lrt-cinema:--demosaic amaze --fc-suppress 3``."""
    name, _, args = spec.partition(":")
    if name not in ENGINES:
        raise SystemExit(f"unknown engine {name!r}; known: {sorted(ENGINES)}")
    if name == "lrt-cinema" and args:
        return LrtCinema(args.split(), label=f"lrt-cinema[{args}]")
    return ENGINES[name]()
