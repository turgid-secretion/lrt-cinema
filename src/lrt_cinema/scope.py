"""The supported-settings contract: what lrt-cinema renders, and what it refuses.

Every ``crs:`` (Camera Raw Settings) attribute and struct a Lightroom/LRT XMP can
carry is classified here into one of five support levels:

* ``validated``   — applied, and measured against a fresh Lightroom export at the
  base-look floor (evidence row in CLAIMS.md). Silent.
* ``approximate`` — applied, but either not yet measured against Lightroom or
  measured and known to differ. Warned once per render, with the evidence.
* ``not-applied`` — has a pixel effect in Lightroom that we do not reproduce, but
  the render is still a faithful image of everything else (noise reduction,
  grain, defringe). Warned once per render.
* ``unsupported`` — has a pixel effect we do not reproduce AND the result would
  be a materially different picture (crop, lens/perspective geometry, vignette,
  Dehaze, local masks with geometry, per-channel curves, ...). The render is
  REFUSED unless ``--allow-unsupported`` is passed.
* ``metadata``    — no pixel effect for a modern (PV2012+) XMP.

Any ``crs:`` attribute not in the table and carrying a non-zero/true value is
reported as ``unrecognized`` (warned, not refused) so a future Lightroom field is
never dropped silently.

The audit reads the raw XML directly (NOT via ``xmp_parser``) so it checks the
file, not our interpretation of it — the same discipline as the 2026-06-10 XMP
census. Attribute names follow ExifTool's ``Image::ExifTool::XMP::crs`` table
(exiftool master, lib/Image/ExifTool/XMP.pm).
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from defusedxml import ElementTree as DefusedET

CRS_NS = "http://ns.adobe.com/camera-raw-settings/1.0/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"


def _crs(name: str) -> str:
    return f"{{{CRS_NS}}}{name}"


def _rdf(name: str) -> str:
    return f"{{{RDF_NS}}}{name}"


class Support(str, Enum):
    VALIDATED = "validated"
    APPROXIMATE = "approximate"
    NOT_APPLIED = "not-applied"
    UNSUPPORTED = "unsupported"
    METADATA = "metadata"
    UNRECOGNIZED = "unrecognized"


@dataclass(frozen=True)
class Rule:
    support: Support
    note: str
    # Value at which the attribute has no effect. A float, a bool, or None
    # (None = metadata; never "set").
    default: float | bool | None = 0.0


def _r(support: Support, note: str, default: float | bool | None = 0.0) -> Rule:
    return Rule(support, note, default)


V, A, N, U, M = (Support.VALIDATED, Support.APPROXIMATE, Support.NOT_APPLIED,
                 Support.UNSUPPORTED, Support.METADATA)

_HSL_BANDS = ("Red", "Orange", "Yellow", "Green", "Aqua", "Blue", "Purple", "Magenta")

# ---------------------------------------------------------------------------
# The contract. Keep notes short: they are printed to users.
# ---------------------------------------------------------------------------
RULES: dict[str, Rule] = {
    # --- white balance + exposure -------------------------------------------
    "Temperature": _r(V, "develop WB, applied before demosaic", None),
    "Tint": _r(V, "develop WB, applied before demosaic", None),
    "Exposure2012": _r(V, "scene-referred gain; CALEXP probe at the base-look floor"),
    # --- basic tone ---------------------------------------------------------
    "Contrast2012": _r(A, "known inaccurate: -50 measured dE 17.2 vs Lightroom"),
    "Highlights2012": _r(A, "probe-calibrated local translation; v5 awaits owner review"),
    "Shadows2012": _r(A, "probe-calibrated local translation; v5 awaits owner review"),
    "Whites2012": _r(A, "not applied on the faithful path; perceptual path only"),
    "Blacks2012": _r(A, "known inaccurate: +50 measured dE 7.8, wrong curve shape"),
    "Texture": _r(A, "not applied on the faithful path; perceptual path only"),
    "Clarity2012": _r(A, "not applied on the faithful path; perceptual path only"),
    "Vibrance": _r(A, "implemented; not yet measured against Lightroom"),
    "Saturation": _r(A, "implemented; not yet measured against Lightroom"),
    "ToneCurvePV2012": _r(A, "master point curve; not yet measured against Lightroom"),
    # --- detail ---------------------------------------------------------------
    "Sharpness": _r(A, "applied only with --capture-sharpen xmp|acr (default off)"),
    "SharpenRadius": _r(M, "rides with Sharpness", None),
    "SharpenDetail": _r(M, "rides with Sharpness", None),
    "SharpenEdgeMasking": _r(M, "rides with Sharpness", None),
    "LuminanceSmoothing": _r(N, "luminance noise reduction is not applied"),
    "LuminanceNoiseReductionDetail": _r(M, "rides with LuminanceSmoothing", None),
    "LuminanceNoiseReductionContrast": _r(M, "rides with LuminanceSmoothing", None),
    "ColorNoiseReduction": _r(N, "colour noise reduction is not applied"),
    "ColorNoiseReductionDetail": _r(M, "rides with ColorNoiseReduction", None),
    "ColorNoiseReductionSmoothness": _r(M, "rides with ColorNoiseReduction", None),
    "GrainAmount": _r(N, "film grain is not applied"),
    "GrainSize": _r(M, "rides with GrainAmount", None),
    "GrainFrequency": _r(M, "rides with GrainAmount", None),
    "GrainSeed": _r(M, "rides with GrainAmount", None),
    # --- optics ---------------------------------------------------------------
    "AutoLateralCA": _r(N, "XMP CA removal is not read; --ca-correct is separate"),
    "Defringe": _r(N, "defringe is not applied"),
    "DefringePurpleAmount": _r(N, "defringe is not applied"),
    "DefringeGreenAmount": _r(N, "defringe is not applied"),
    "LensProfileEnable": _r(U, "lens profile corrections (distortion, vignetting) not applied"),
    "LensManualDistortionAmount": _r(U, "manual distortion correction not applied"),
    "VignetteAmount": _r(U, "manual lens vignetting not applied"),
    "ChromaticAberrationR": _r(N, "legacy manual CA is not applied"),
    "ChromaticAberrationB": _r(N, "legacy manual CA is not applied"),
    # --- geometry ---------------------------------------------------------------
    "HasCrop": _r(U, "crop and straighten are not applied", False),
    "PerspectiveVertical": _r(U, "transform is not applied"),
    "PerspectiveHorizontal": _r(U, "transform is not applied"),
    "PerspectiveRotate": _r(U, "transform is not applied"),
    "PerspectiveScale": _r(U, "transform is not applied", 100.0),
    "PerspectiveAspect": _r(U, "transform is not applied"),
    "PerspectiveX": _r(U, "transform is not applied"),
    "PerspectiveY": _r(U, "transform is not applied"),
    "PerspectiveUpright": _r(U, "Upright is not applied"),
    # --- effects / colour ---------------------------------------------------------
    "Dehaze": _r(U, "Dehaze is not applied"),
    "PostCropVignetteAmount": _r(U, "post-crop vignette is not applied"),
    "ConvertToGrayscale": _r(U, "black & white conversion is not applied", False),
    "ParametricShadows": _r(U, "parametric tone curve is not applied"),
    "ParametricDarks": _r(U, "parametric tone curve is not applied"),
    "ParametricLights": _r(U, "parametric tone curve is not applied"),
    "ParametricHighlights": _r(U, "parametric tone curve is not applied"),
    "ParametricShadowSplit": _r(U, "parametric tone curve is not applied", 25.0),
    "ParametricMidtoneSplit": _r(U, "parametric tone curve is not applied", 50.0),
    "ParametricHighlightSplit": _r(U, "parametric tone curve is not applied", 75.0),
    "HDREditMode": _r(U, "HDR editing mode is not supported"),
    # --- colour grading (Split Toning aliases onto Color Grade) -------------------
    "SplitToningShadowSaturation": _r(A, "Color Grade: shadows measured dE 17.9 vs Lightroom"),
    "SplitToningHighlightSaturation": _r(A, "Color Grade: not yet measured against Lightroom"),
    **{
        f"ColorGrade{w}{c}": _r(A, "Color Grade: not yet measured against Lightroom")
        for w in ("Shadow", "Midtone", "Highlight", "Global")
        for c in ("Hue", "Sat", "Lum")
    },
    "ColorGradeShadowSat": _r(A, "Color Grade: shadows measured dE 17.9 vs Lightroom"),
    # Hue, Blending and Balance have no effect while every wheel's Sat/Lum is 0
    # (production LRT XMPs carry ColorGradeBlending="0", not LR's UI default 50),
    # so they never trigger on their own; the Sat/Lum fields above do.
    **{name: _r(M, "rides with the Color Grade saturation/luminance fields", None)
       for name in ("ColorGradeShadowHue", "ColorGradeMidtoneHue", "ColorGradeHighlightHue",
                    "ColorGradeGlobalHue", "ColorGradeBlending", "ColorGradeBalance",
                    "SplitToningShadowHue", "SplitToningHighlightHue",
                    "SplitToningBalance")},
    # --- HSL ------------------------------------------------------------------
    **{
        f"{kind}Adjustment{band}": _r(
            A,
            ("HSL: +50 measured dE 0.18 vs Lightroom; other values unmeasured"
             if (kind, band) == ("Saturation", "Blue")
             else "HSL: implemented; this band not yet measured against Lightroom"),
        )
        for kind in ("Hue", "Saturation", "Luminance")
        for band in _HSL_BANDS
    },
    **{f"GrayMixer{b}": _r(M, "only used with ConvertToGrayscale", None) for b in _HSL_BANDS},
    # --- metadata / no pixel effect for a PV2012+ XMP -----------------------------
    **{name: _r(M, "metadata", None) for name in (
        "Version", "ProcessVersion", "CompatibleVersion", "WhiteBalance", "HasSettings",
        "AlreadyApplied", "RawFileName", "Converter", "CameraProfileDigest",
        "ToneCurveName", "ToneCurveName2012", "ToneCurve",
        "CropTop", "CropLeft", "CropBottom", "CropRight", "CropAngle", "CropWidth",
        "CropHeight", "CropUnits", "CropUnit", "CropConstrainToWarp",
        "CropConstrainToUnitSquare",
        "LensProfileSetup", "LensProfileName", "LensProfileFilename", "LensProfileDigest",
        "LensProfileDistortionScale", "LensProfileChromaticAberrationScale",
        "LensProfileVignettingScale", "LensProfileIsEmbedded",
        "VignetteMidpoint", "PostCropVignetteMidpoint", "PostCropVignetteFeather",
        "PostCropVignetteRoundness", "PostCropVignetteStyle",
        "PostCropVignetteHighlightContrast", "OverrideLookVignette",
        "DefringePurpleHueLo", "DefringePurpleHueHi", "DefringeGreenHueLo",
        "DefringeGreenHueHi",
        "UprightVersion", "UprightCenterMode", "UprightCenterNormX", "UprightCenterNormY",
        "UprightFocalMode", "UprightFocalLength35mm", "UprightPreview",
        "UprightTransformCount", "UprightDependentDigest", "UprightGuidedDependentDigest",
        "UprightFourSegmentsCount",
        "AutoTone", "AutoBrightness", "AutoContrast", "AutoExposure", "AutoShadows",
        "AutoWhiteVersion", "AutoToneDigest", "AutoToneDigestNoSat",
        "DefaultAutoTone", "DefaultAutoGray", "DefaultsSpecificToSerial",
        "DefaultsSpecificToISO", "DNGIgnoreSidecars", "JPEGHandling", "TIFFHandling",
        "ToggleStyleDigest", "ToggleStyleAmount", "IncrementalTemperature",
        "IncrementalTint", "SDRBrightness", "SDRContrast", "SDRHighlights",
        "SDRShadows", "SDRWhites", "SDRBlend", "HDRMaxValue",
        "What", "CorrectionName", "CorrectionAmount", "CorrectionActive",
        "CorrectionSyncID", "CorrectionReferenceX", "CorrectionReferenceY",
        "RangeMaskMapInfo", "CurveRefineSaturation",
    )},
    "CameraProfile": _r(M, "profile comes from --dcp / auto-detect (Camera Standard first)",
                        None),
    # Legacy PV2003/PV2010 sliders: inert when ProcessVersion is PV2012+; a legacy
    # ProcessVersion is refused as a whole (see _LEGACY_PV_BELOW).
    **{name: _r(M, "legacy process-version slider (inert under PV2012+)", None) for name in (
        "Exposure", "Contrast", "Brightness", "Shadows", "FillLight", "HighlightRecovery",
        "Clarity", "Smoothness", "ShadowTint", "RedHue", "RedSaturation", "GreenHue",
        "GreenSaturation", "BlueHue", "BlueSaturation", "MoireFilter", "ToneMapStrength",
        "Highlight2012",
    )},
}

# ProcessVersion strings below this are pre-PV2012 (PV2012 = "6.7").
_LEGACY_PV_BELOW = 6.7

# Per-channel PV2012 curves: refused unless identity.
_CHANNEL_CURVES = ("ToneCurvePV2012Red", "ToneCurvePV2012Green", "ToneCurvePV2012Blue")
_IDENTITY_CURVE = {(0.0, 0.0), (255.0, 255.0)}

# Struct-valued local adjustments. LRT's own internal-use mask corrections carry
# deflicker / Holy Grail / global exposure and ARE rendered (exposure only).
_LRT_INTERNAL_MASKS = frozenset({
    "#LRT internal use (HG)", "#LRT internal use (Deflicker)", "#LRT internal use (Global)",
})
_LOCAL_CONTAINERS = (
    "MaskGroupBasedCorrections", "GradientBasedCorrections",
    "CircularGradientBasedCorrections", "PaintBasedCorrections", "DepthBasedCorrections",
)
# Local* attributes whose neutral value is not 0 (exempt from the non-zero test).
# LocalToningHue only acts with LocalToningSaturation; LRT 7.5 scaffold masks
# carry LocalToningHue="230" with zero saturation (5,033-frame census, 2026-12-05).
_LOCAL_NONZERO_DEFAULTS = frozenset({"LocalCurveRefineSaturation", "LocalToningHue"})


@dataclass
class Finding:
    """One (attribute, support level) observed in a sidecar set."""

    key: str
    support: Support
    note: str
    frames: set[int] = field(default_factory=set)


@dataclass
class Audit:
    """Aggregated contract audit over a set of XMP sidecars."""

    findings: dict[tuple[str, Support], Finding] = field(default_factory=dict)
    n_files: int = 0

    def add(self, key: str, support: Support, note: str, frame: int) -> None:
        f = self.findings.get((key, support))
        if f is None:
            f = self.findings[(key, support)] = Finding(key, support, note)
        f.frames.add(frame)

    def by_support(self, support: Support) -> list[Finding]:
        return sorted((f for f in self.findings.values() if f.support is support),
                      key=lambda f: f.key)

    @property
    def unsupported(self) -> list[Finding]:
        return self.by_support(Support.UNSUPPORTED)


def _as_float(value: str) -> float | None:
    v = value.strip()
    if v.lower() in ("true", "false"):
        return 1.0 if v.lower() == "true" else 0.0
    try:
        f = float(v)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _is_set(rule: Rule, value: str) -> bool:
    if rule.default is None:
        return False
    f = _as_float(value)
    if f is None:
        return False
    default = float(rule.default)
    return not math.isclose(f, default, abs_tol=1e-9)


def _curve_points(elem: ET.Element) -> set[tuple[float, float]]:
    pts: set[tuple[float, float]] = set()
    seq = elem.find(_rdf("Seq"))
    for li in (seq.findall(_rdf("li")) if seq is not None else []):
        parts = (li.text or "").split(",")
        if len(parts) == 2:
            x, y = _as_float(parts[0]), _as_float(parts[1])
            if x is not None and y is not None:
                pts.add((x, y))
    return pts


def _struct_items(elem: ET.Element) -> list[ET.Element]:
    """The rdf:Description items of an rdf:Seq/Bag-valued crs struct."""
    items: list[ET.Element] = []
    for container in (elem.find(_rdf("Seq")), elem.find(_rdf("Bag"))):
        if container is None:
            continue
        for li in container.findall(_rdf("li")):
            inner = li.find(_rdf("Description"))
            items.append(inner if inner is not None else li)
    return items


def _nonzero_locals(item: ET.Element, allow: frozenset[str] = frozenset()) -> list[str]:
    out = []
    for qname, value in item.attrib.items():
        if not qname.startswith(f"{{{CRS_NS}}}Local"):
            continue
        name = qname.split("}", 1)[1]
        if name in allow or name in _LOCAL_NONZERO_DEFAULTS:
            continue
        f = _as_float(value)
        if f is not None and f != 0.0:
            out.append(name)
    return sorted(out)


def _audit_local(container: str, elem: ET.Element, frame: int, audit: Audit) -> None:
    for item in _struct_items(elem):
        name = item.get(_crs("CorrectionName"), "")
        if container == "MaskGroupBasedCorrections" and name in _LRT_INTERNAL_MASKS:
            extra = _nonzero_locals(item, allow=frozenset({"LocalExposure2012"}))
            if extra:
                audit.add(f"{container}[{name}]", Support.UNSUPPORTED,
                          f"LRT internal mask carries {', '.join(extra)}; only "
                          "exposure is rendered", frame)
            continue
        if container == "RetouchAreas":
            continue
        locals_set = _nonzero_locals(item)
        if locals_set:
            label = f"{container}[{name}]" if name else container
            audit.add(label, Support.UNSUPPORTED,
                      f"local adjustment ({', '.join(locals_set)}) is not rendered", frame)


def audit_description(desc: ET.Element, frame: int, audit: Audit) -> None:
    """Classify every crs: attribute and struct on one rdf:Description."""
    for qname, value in desc.attrib.items():
        if not qname.startswith(f"{{{CRS_NS}}}"):
            continue
        name = qname.split("}", 1)[1]
        if name == "ProcessVersion":
            pv = _as_float(value)
            if pv is not None and pv < _LEGACY_PV_BELOW:
                audit.add("ProcessVersion", Support.UNSUPPORTED,
                          f"legacy process version {value.strip()} (PV2012+ required)",
                          frame)
            continue
        rule = RULES.get(name)
        if rule is None:
            f = _as_float(value)
            if f is not None and f != 0.0:
                audit.add(name, Support.UNRECOGNIZED,
                          "not in the contract table; not applied", frame)
            continue
        if rule.support is Support.METADATA:
            continue
        if _is_set(rule, value):
            audit.add(name, rule.support, rule.note, frame)

    for child in desc:
        if not child.tag.startswith(f"{{{CRS_NS}}}"):
            continue
        name = child.tag.split("}", 1)[1]
        if name in _CHANNEL_CURVES:
            pts = _curve_points(child)
            if pts and pts != _IDENTITY_CURVE:
                audit.add(name, Support.UNSUPPORTED,
                          "per-channel tone curve is not applied", frame)
        elif name == "ToneCurvePV2012":
            pts = _curve_points(child)
            if pts and pts != _IDENTITY_CURVE:
                audit.add(name, RULES[name].support, RULES[name].note, frame)
        elif name in _LOCAL_CONTAINERS:
            _audit_local(name, child, frame, audit)
        elif name == "RetouchAreas":
            if _struct_items(child):
                audit.add(name, Support.UNSUPPORTED, "spot removal is not applied", frame)
        elif name == "Look":
            items = _struct_items(child) or [d for d in child.findall(_rdf("Description"))]
            look_name = next((i.get(_crs("Name")) for i in items if i.get(_crs("Name"))),
                             child.get(_crs("Name")))
            if look_name:
                audit.add(f"Look[{look_name}]", Support.UNSUPPORTED,
                          "creative profile / look table is not applied", frame)
        elif name == "PointColors":
            if _struct_items(child) or (child.text or "").strip():
                audit.add(name, Support.UNSUPPORTED, "Point Color is not applied", frame)
        elif name == "LensBlur":
            items = _struct_items(child) or child.findall(_rdf("Description"))
            if any((i.get(_crs("Active")) or "").lower() == "true" for i in items):
                audit.add(name, Support.UNSUPPORTED, "Lens Blur is not applied", frame)


def audit_file(path: Path, frame: int, audit: Audit) -> None:
    root = DefusedET.parse(str(path)).getroot()
    rdf = root.find(_rdf("RDF"))
    if rdf is None:
        return
    audit.n_files += 1
    for desc in rdf.findall(_rdf("Description")):
        audit_description(desc, frame, audit)


def sidecar_for(raw: Path) -> Path | None:
    """Same lookup order as xmp_parser.parse_sequence: IMG.NEF.xmp, then IMG.xmp."""
    for cand in (raw.with_suffix(raw.suffix + ".xmp"), raw.with_suffix(".xmp")):
        if cand.exists():
            return cand
    return None


def audit_sequence(folder: Path, source_frames: Iterable[str],
                   frame_range: range | None = None) -> Audit:
    """Audit every sidecar of a sequence (optionally only frames in ``frame_range``).

    Unreadable sidecars are skipped here; ``parse_sequence`` already warns about them.
    """
    audit = Audit()
    for idx, name in enumerate(source_frames):
        if frame_range is not None and idx not in frame_range:
            continue
        xmp = sidecar_for(Path(folder) / name)
        if xmp is None:
            continue
        try:
            audit_file(xmp, idx, audit)
        except (ET.ParseError, ValueError, OSError):
            continue
    return audit


def _frames_label(frames: set[int], total: int) -> str:
    return f"{len(frames)}/{total} frame(s)"


def format_audit(audit: Audit, total_frames: int) -> str:
    """Human-readable summary, worst first. Empty string when nothing to report."""
    lines: list[str] = []
    order = (
        (Support.UNSUPPORTED, "UNSUPPORTED (render refused unless --allow-unsupported)"),
        (Support.UNRECOGNIZED, "UNRECOGNIZED (not in the contract; NOT applied)"),
        (Support.NOT_APPLIED, "NOT APPLIED (render proceeds without it)"),
        (Support.APPROXIMATE, "APPROXIMATE (applied; may not match Lightroom)"),
    )
    for support, title in order:
        found = audit.by_support(support)
        if not found:
            continue
        lines.append(f"{title}:")
        for f in found:
            lines.append(f"  - crs:{f.key} on {_frames_label(f.frames, total_frames)}: "
                         f"{f.note}")
    return "\n".join(lines) + ("\n" if lines else "")


def format_contract() -> str:
    """The full contract table, grouped by support level (for `lrt-cinema scope`)."""
    lines = ["lrt-cinema supported-settings contract", ""]
    groups = (
        (Support.VALIDATED, "Validated against Lightroom"),
        (Support.APPROXIMATE, "Applied, approximate (warned)"),
        (Support.NOT_APPLIED, "Not applied (warned; render proceeds)"),
        (Support.UNSUPPORTED, "Unsupported (render refused unless --allow-unsupported)"),
    )
    for support, title in groups:
        lines.append(f"{title}:")
        for name in sorted(n for n, r in RULES.items() if r.support is support):
            lines.append(f"  crs:{name:<34} {RULES[name].note}")
        lines.append("")
    lines += [
        "Also refused when set: per-channel tone curves (ToneCurvePV2012Red/Green/Blue),",
        "local masks and gradients other than LRT's internal exposure masks, spot",
        "removal, creative profiles (crs:Look), Point Color, Lens Blur, and any",
        "pre-PV2012 process version.",
        "Attributes not listed above are reported as unrecognized and not applied.",
    ]
    return "\n".join(lines) + "\n"
