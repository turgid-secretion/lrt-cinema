"""Engine-agnostic image-quality battery for raw renderers.

Contract: an engine turns (raw, xmp) into a 16-bit sRGB TIFF. Everything in
this package works on those TIFFs and on construction truth; nothing here
imports ``lrt_cinema`` (``src/``), so the battery survives an engine swap.

Plan: https://claude.ai/artifact/HVs8dfZpshrEoX3FmRJ4mY (owner-approved
steps 1-4, 2026-12-05).
"""
