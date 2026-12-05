"""Read rendered TIFFs, check the output contract, put two renders on one grid."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Render:
    """A decoded render: display-encoded sRGB in [0, 1], plus contract facts."""

    path: Path
    rgb: np.ndarray  # (H, W, 3) float64, sRGB-encoded (NOT linear)
    dtype: str
    has_icc: bool
    orientation: int | None
    software: str | None


def sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def read_render(path: str | Path) -> Render:
    import tifffile

    path = Path(path)
    with tifffile.TiffFile(path) as tf:
        page = tf.pages[0]
        arr = page.asarray()
        tags = page.tags
        has_icc = 34675 in tags  # InterColorProfile
        orient = tags.get(274)
        soft = tags.get(305)
        orientation = int(orient.value) if orient is not None else None
        software = str(soft.value) if soft is not None else None
    dtype = str(arr.dtype)
    if arr.ndim == 2:
        arr = np.repeat(arr[..., None], 3, axis=-1)
    arr = arr[..., :3]
    if np.issubdtype(arr.dtype, np.integer):
        rgb = arr.astype(np.float64) / float(np.iinfo(arr.dtype).max)
    else:
        rgb = np.clip(arr.astype(np.float64), 0.0, 1.0)
    return Render(path, rgb, dtype, has_icc, orientation, software)


def contract_report(r: Render, expect_shape: tuple[int, int] | None = None) -> dict:
    """Family I: the output contract every engine must meet for LRT ingest."""
    rep = {
        "dtype": r.dtype,
        "uint16": r.dtype == "uint16",
        "icc": r.has_icc,
        "orientation_top_left": r.orientation in (None, 1),
        "shape": list(r.rgb.shape[:2]),
    }
    rep["pass"] = rep["uint16"] and rep["icc"] and rep["orientation_top_left"]
    if expect_shape is not None:
        # informational: engines may render a larger grid (lrt-cinema 4032x6032)
        # and are centre-cropped onto the reference grid for scoring
        rep["on_reference_grid"] = tuple(r.rgb.shape[:2]) == tuple(expect_shape)
    return rep


def center_crop(a: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """Crop ``a`` symmetrically to ``shape`` (e.g. lrt-cinema 4032x6032 ->
    LR's 4016x6016, the 8 px border the bake-off measured)."""
    h, w = shape
    H, W = a.shape[:2]
    if h > H or w > W:
        raise ValueError(f"cannot crop {a.shape[:2]} to {shape}")
    y0, x0 = (H - h) // 2, (W - w) // 2
    return a[y0 : y0 + h, x0 : x0 + w]


def registration_shift(
    test: np.ndarray, ref: np.ndarray, search: int = 3, size: int = 1024
) -> tuple[tuple[int, int], dict]:
    """Integer shift (dy, dx) of ``test`` that best matches ``ref`` on a
    central luma crop, by mean |diff| (the bake-off's registration check).

    Returns the best shift and the score table, so a non-zero best shift is
    visible in the scorecard instead of silently inflating every metric.
    """
    def luma(x: np.ndarray) -> np.ndarray:
        return x[..., 0] * 0.2126 + x[..., 1] * 0.7152 + x[..., 2] * 0.0722

    H, W = ref.shape[:2]
    s = min(size, H - 2 * search, W - 2 * search)
    y0, x0 = (H - s) // 2, (W - s) // 2
    r = luma(ref[y0 : y0 + s, x0 : x0 + s])
    lt = luma(test)
    scores = {}
    for dy in range(-search, search + 1):
        for dx in range(-search, search + 1):
            t = lt[y0 + dy : y0 + dy + s, x0 + dx : x0 + dx + s]
            scores[(dy, dx)] = float(np.mean(np.abs(t - r)))
    best = min(scores, key=scores.get)
    return best, {f"{k[0]},{k[1]}": v for k, v in scores.items()}


def to_common_grid(test: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """Centre-crop the larger render onto the reference grid."""
    if test.shape[:2] == ref.shape[:2]:
        return test
    return center_crop(test, ref.shape[:2])
