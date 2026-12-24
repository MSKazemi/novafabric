"""The audit profile loader validates control requirements and weights.

It refuses a control with no required requirements (every requirement
``required: false``), as it refuses one with no requirements at all. It refuses a
weight that is not a finite number greater than 0, and reports a YAML document
nested too deeply to parse as a named validation error.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.compliance.audit.loader import ProfileValidationError, load_profile

_HEADER = """\
id: custom
name: Custom
framework: In-house
version: 1
controls:
"""


def _profile(tmp_path: Path, controls: str) -> Path:
    path = tmp_path / "profile.yaml"
    path.write_text(_HEADER + controls)
    return path


_OPTIONAL_ONLY = """\
  - id: C-OPT
    title: Optional only
    description: Every requirement is optional.
    evidence_requirements:
      - evidence_type: lineage
        required: false
        description: lineage present
      - evidence_type: seal_signature
        required: false
        description: seal present
"""


def test_a_control_with_only_optional_evidence_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProfileValidationError) as info:
        load_profile(str(_profile(tmp_path, _OPTIONAL_ONLY)))
    message = str(info.value)
    assert "'C-OPT'" in message
    assert "no required evidence" in message
    assert "controls[0]" in message


def test_a_control_with_one_required_and_optional_evidence_loads(tmp_path: Path) -> None:
    controls = """\
  - id: C-MIX
    title: Mixed
    description: One required, one optional.
    evidence_requirements:
      - evidence_type: model_calls
        description: model calls present
      - evidence_type: lineage
        required: false
        description: lineage present
"""
    profile = load_profile(str(_profile(tmp_path, controls)))
    reqs = profile.controls[0].evidence_requirements
    assert [r.required for r in reqs] == [True, False]


@pytest.mark.parametrize("weight", ["0", "0.0", "-1", ".nan", ".inf", "-.inf"])
def test_a_weight_that_is_not_finite_and_positive_is_refused(
    tmp_path: Path, weight: str
) -> None:
    controls = f"""\
  - id: C-W
    title: Weighted
    description: Has a weight.
    weight: {weight}
    evidence_requirements:
      - evidence_type: model_calls
        description: model calls present
"""
    with pytest.raises(ProfileValidationError) as info:
        load_profile(str(_profile(tmp_path, controls)))
    assert "controls[0].weight" in str(info.value)


def test_a_positive_fractional_weight_loads(tmp_path: Path) -> None:
    controls = """\
  - id: C-W
    title: Weighted
    description: Has a weight.
    weight: 0.5
    evidence_requirements:
      - evidence_type: model_calls
        description: model calls present
"""
    assert load_profile(str(_profile(tmp_path, controls))).controls[0].weight == 0.5


def test_a_default_weight_still_loads(tmp_path: Path) -> None:
    controls = """\
  - id: C-D
    title: Default weight
    description: No weight key.
    evidence_requirements:
      - evidence_type: model_calls
        description: model calls present
"""
    assert load_profile(str(_profile(tmp_path, controls))).controls[0].weight == 1.0


def test_a_deeply_nested_document_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "deep.yaml"
    path.write_text("[" * 5000 + "]" * 5000)
    with pytest.raises(ProfileValidationError) as info:
        load_profile(str(path))
    assert str(path) in str(info.value)


@pytest.mark.parametrize("body", ["", "controls: []\n", "control:\n  - id: C-1\n"])
def test_a_profile_with_no_controls_is_refused(tmp_path: Path, body: str) -> None:
    # Nothing to check is not a pass: `audit map` would exit 0 over zero controls.
    path = tmp_path / "profile.yaml"
    path.write_text(_HEADER.removesuffix("controls:\n") + body)
    with pytest.raises(ProfileValidationError) as info:
        load_profile(str(path))
    assert "no controls" in str(info.value)
