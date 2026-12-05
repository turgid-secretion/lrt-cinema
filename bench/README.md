# bench: engine-agnostic image-quality battery

Scores raw renderers (RAWmakase, lrt-cinema, darktable) against frozen
Lightroom Classic references, on paired metrics, with pass/fail gates.
Plan and rationale: <https://claude.ai/artifact/HVs8dfZpshrEoX3FmRJ4mY>
(owner-approved steps 1–4, 2026-12-05). Nothing here imports `src/`.

| Module | Role |
|---|---|
| `engines.py` | one adapter per engine CLI; `--xmp` sanitising for RAWmakase |
| `imageio.py` | TIFF read, output contract (16-bit, ICC, orientation), grid + registration |
| `colorsci.py` | sRGB→Lab, CIEDE2000 (Sharma 2005 verified), full-frame stats + worst tiles |
| `edges.py` | slanted edge: MTF50/MTF50P, oversharpening, overshoot, lateral CA, edge fringing |
| `articles.py` | clip-edge and CA test DNGs + their corpus (ROIs) |
| `gates.py` | parity (vs LR) and regression (vs own baseline) rules; no metric gated alone |
| `lr_refs.py` | verify LR exports' embedded develop settings; LR-vs-LR floor |
| `calibrate.py` | blind A/B session for the owner; fits gate tolerances to their eyes |
| `run.py` | render × score × gate → `scorecard.json` + generated `scorecard.md` |

## Disk

Renders are ~145 MB each. `bench.run` deletes each render after scoring
unless `--keep-renders` (needed only for `bench.calibrate make`), and writes
runs to `BENCH_OUT`, else the SanDisk drive when mounted
(`/Volumes/SanDisk Extreme Pro 55AF Media/lrt-cinema-bench/runs`), else
`~/lrt-cinema-fixtures/bench-runs`. Do not park large outputs on the Mac's
internal disk.

## Runbook (owner's Mac)

```
python3 -m bench.articles build
python3 -m bench --corpus ~/lrt-cinema-fixtures/test-articles/bench_corpus_edge_v1.json --engines rawmakase lrt-cinema --repeat
python3 -m bench --corpus bench/corpora/probes_v1.json --engines rawmakase lrt-cinema
```

Lightroom references for the edge articles (`test-articles/lr-bench-v1/`):
import the article DNGs with the develop preset matching
`test-articles/bench_neutral.xmp` (Camera Standard, Sharpness 0, NR 0, lens
corrections off), export 16-bit sRGB TIFF, no resize, output sharpening off,
metadata **All**; export a second time into `lr-bench-v1-repeat/`. Then:

```
python3 -m bench.lr_refs verify ~/lrt-cinema-fixtures/test-articles/lr-bench-v1 --expect articles
python3 -m bench.lr_refs floor ~/lrt-cinema-fixtures/test-articles/lr-bench-v1 ~/lrt-cinema-fixtures/test-articles/lr-bench-v1-repeat
```

`verify` fails if any export's embedded settings differ from the pin. The
June 2026 `lr-anchors/` fail it (Adobe Standard, Sharpness 40, colour NR 25).
