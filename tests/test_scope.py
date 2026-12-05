"""Supported-settings contract (scope.py): unsupported XMP settings are refused,
not silently dropped; approximate / not-applied ones are surfaced."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from lrt_cinema import scope
from lrt_cinema.cli import main
from lrt_cinema.scope import Support

FIXTURES = Path(__file__).parent / "fixtures"

_HEAD = """<?xml version="1.0"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    crs:Version="17.0" crs:ProcessVersion="15.4" crs:WhiteBalance="Custom"
    crs:Temperature="4034" crs:Tint="+20" crs:HasCrop="False" crs:CropTop="0"
    crs:CropRight="1" crs:LensProfileEnable="0" crs:Dehaze="0"
    crs:ParametricShadowSplit="25" crs:PerspectiveScale="100"
    crs:ColorGradeBlending="50" crs:CameraProfile="Camera Standard"
    {attrs}>
   {children}
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
"""

_IDENTITY_RED = """<crs:ToneCurvePV2012Red><rdf:Seq><rdf:li>0, 0</rdf:li>
   <rdf:li>255, 255</rdf:li></rdf:Seq></crs:ToneCurvePV2012Red>"""


def _render(attrs: str = "", children: str = "") -> str:
    """The base XMP with ``attrs`` overriding any same-named default attribute."""
    import re
    head = _HEAD
    for name in re.findall(r"crs:(\w+)=", attrs):
        head = re.sub(rf'crs:{name}="[^"]*" ?', "", head)
    return head.format(attrs=attrs, children=children)


def _xmp(tmp_path: Path, attrs: str = "", children: str = "", name: str = "a.xmp") -> Path:
    p = tmp_path / name
    p.write_text(_render(attrs, children))
    return p


def _audit(path: Path) -> scope.Audit:
    audit = scope.Audit()
    scope.audit_file(path, 0, audit)
    return audit


def _keys(audit: scope.Audit, support: Support) -> set[str]:
    return {f.key for f in audit.by_support(support)}


def test_lr_defaults_and_production_style_xmp_are_clean(tmp_path):
    # Defaults written explicitly (HasCrop False, LensProfileEnable 0, splits at
    # their neutral values, identity channel curve) must not trip anything.
    audit = _audit(_xmp(tmp_path, children=_IDENTITY_RED))
    assert audit.findings == {}


@pytest.mark.parametrize("attrs,key", [
    ('crs:LensProfileEnable="1"', "LensProfileEnable"),
    ('crs:HasCrop="True"', "HasCrop"),
    ('crs:Dehaze="+15"', "Dehaze"),
    ('crs:PostCropVignetteAmount="-20"', "PostCropVignetteAmount"),
    ('crs:ConvertToGrayscale="True"', "ConvertToGrayscale"),
    ('crs:PerspectiveUpright="1"', "PerspectiveUpright"),
    ('crs:ProcessVersion="5.7"', "ProcessVersion"),
])
def test_geometry_and_effects_are_unsupported(tmp_path, attrs, key):
    assert key in _keys(_audit(_xmp(tmp_path, attrs=attrs)), Support.UNSUPPORTED)


def test_lrt_internal_exposure_masks_are_rendered_but_user_masks_are_refused():
    audit = scope.Audit()
    scope.audit_file(FIXTURES / "synthetic_real_lrt_mask_offsets.xmp", 0, audit)
    unsupported = _keys(audit, Support.UNSUPPORTED)
    # "LRT Mask 1" carries LocalExposure2012=0.5 on a user mask → refused.
    assert unsupported == {"MaskGroupBasedCorrections[LRT Mask 1]"}


def test_lrt_internal_mask_with_non_exposure_local_is_refused(tmp_path):
    children = """<crs:MaskGroupBasedCorrections><rdf:Seq><rdf:li>
      <rdf:Description crs:CorrectionName="#LRT internal use (Deflicker)"
        crs:LocalExposure2012="0.02" crs:LocalContrast2012="0.3"/>
    </rdf:li></rdf:Seq></crs:MaskGroupBasedCorrections>"""
    audit = _audit(_xmp(tmp_path, children=children))
    assert _keys(audit, Support.UNSUPPORTED) == {
        "MaskGroupBasedCorrections[#LRT internal use (Deflicker)]"}


def test_zeroed_scaffold_masks_are_clean(tmp_path):
    # Production census: "LRT Mask 1-5" scaffolds carry zero adjustments.
    children = """<crs:MaskGroupBasedCorrections><rdf:Seq><rdf:li>
      <rdf:Description crs:CorrectionName="LRT Mask 1" crs:LocalExposure2012="0"
        crs:LocalCurveRefineSaturation="100"/>
    </rdf:li></rdf:Seq></crs:MaskGroupBasedCorrections>"""
    assert _audit(_xmp(tmp_path, children=children)).findings == {}


def test_channel_curve_refused_only_when_not_identity(tmp_path):
    bent = _IDENTITY_RED.replace("255, 255", "255, 230")
    assert "ToneCurvePV2012Red" in _keys(
        _audit(_xmp(tmp_path, children=bent)), Support.UNSUPPORTED)


def test_noise_reduction_is_not_applied_and_contrast_is_approximate(tmp_path):
    audit = _audit(_xmp(tmp_path, attrs='crs:ColorNoiseReduction="25" crs:Contrast2012="+30"'))
    assert _keys(audit, Support.NOT_APPLIED) == {"ColorNoiseReduction"}
    assert _keys(audit, Support.APPROXIMATE) == {"Contrast2012"}
    assert not audit.unsupported


def test_unknown_attribute_is_reported_not_dropped(tmp_path):
    audit = _audit(_xmp(tmp_path, attrs='crs:FutureSlider2031="12"'))
    assert _keys(audit, Support.UNRECOGNIZED) == {"FutureSlider2031"}


def test_validated_settings_are_silent(tmp_path):
    audit = _audit(_xmp(tmp_path, attrs='crs:Exposure2012="+0.7"'))
    assert {f.support for f in audit.findings.values()} == {Support.VALIDATED}
    assert scope.format_audit(audit, 1) == ""


def test_creative_look_is_refused(tmp_path):
    children = """<crs:Look><rdf:Description crs:Name="Adobe Vivid" crs:Amount="1"/>
    </crs:Look>"""
    assert "Look[Adobe Vivid]" in _keys(
        _audit(_xmp(tmp_path, children=children)), Support.UNSUPPORTED)


# --- CLI ---------------------------------------------------------------------


def _folder(tmp_path: Path, attrs: str) -> Path:
    src = tmp_path / "input"
    src.mkdir()
    for i in (1, 2):
        (src / f"frame_000{i}.CR3").write_bytes(b"raw-stub")
    _xmp(src, attrs=attrs, name="frame_0001.CR3.xmp")
    shutil.copy(FIXTURES / "synthetic_keyframe_b.xmp", src / "frame_0002.CR3.xmp")
    return src


def test_render_refuses_unsupported_settings(tmp_path, capsys):
    src = _folder(tmp_path, 'crs:LensProfileEnable="1"')
    rc = main(["render", "--input", str(src), "--output", str(tmp_path / "out"),
               "--dry-run", "--quiet"])
    err = capsys.readouterr().err
    assert rc == 3
    assert "crs:LensProfileEnable on 1/2 frame(s)" in err
    assert "--allow-unsupported" in err


def test_render_allow_unsupported_proceeds(tmp_path, capsys):
    src = _folder(tmp_path, 'crs:LensProfileEnable="1"')
    rc = main(["render", "--input", str(src), "--output", str(tmp_path / "out"),
               "--dry-run", "--quiet", "--allow-unsupported"])
    assert rc == 0
    assert "rendering WITHOUT the unsupported" in capsys.readouterr().err


def test_render_audit_respects_frame_range(tmp_path, capsys):
    # The unsupported setting sits on frame 0; rendering only frame 1 is fine.
    src = _folder(tmp_path, 'crs:LensProfileEnable="1"')
    rc = main(["render", "--input", str(src), "--output", str(tmp_path / "out"),
               "--from-frame", "1", "--dry-run", "--quiet"])
    assert rc == 0


def test_inspect_reports_contract_findings(tmp_path, capsys):
    src = _folder(tmp_path, 'crs:Dehaze="20" crs:ColorNoiseReduction="25"')
    assert main(["inspect", "--input", str(src)]) == 0
    out = capsys.readouterr().out
    assert "crs:Dehaze on 1/2 frame(s)" in out
    assert "crs:ColorNoiseReduction on 1/2 frame(s)" in out


def test_scope_command_prints_contract(capsys):
    assert main(["scope"]) == 0
    out = capsys.readouterr().out
    assert "crs:LensProfileEnable" in out
    assert "crs:Exposure2012" in out
    assert "Unsupported (render refused" in out


def test_every_rule_has_a_note_and_known_support():
    for name, rule in scope.RULES.items():
        assert rule.note, name
        assert rule.support in Support


def test_production_shaped_lrt_sidecar_flags_only_nr_and_sharpening():
    """Every attribute of the owner's 5,033-frame LRT 7.5.3 sequence (census
    2026-12-05): the contract must flag only colour NR (not applied) and
    Sharpness (approximate) — no false refusals from LRT's scaffold masks
    (LocalToningHue=230) or ColorGradeBlending=0."""
    audit = scope.Audit()
    scope.audit_file(FIXTURES / "production_like_lrt753.xmp", 0, audit)
    reported = {(f.key, f.support) for f in audit.findings.values()
                if f.support is not Support.VALIDATED}
    assert reported == {("ColorNoiseReduction", Support.NOT_APPLIED),
                        ("Sharpness", Support.APPROXIMATE)}


def test_production_shaped_sidecar_still_parses():
    from lrt_cinema.xmp_parser import parse_xmp_file
    ops, _, _, rating, mask_offsets = parse_xmp_file(FIXTURES / "production_like_lrt753.xmp")
    assert (ops.temperature_k, ops.tint, ops.sharpness) == (4034, 20, 25.0)
    assert rating == 0
    assert mask_offsets == [("deflicker", -0.01383794)]
