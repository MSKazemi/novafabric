"""An asset spec refuses NaN and infinity instead of storing them as null.

A spec is stored with ``model_dump_json()``, which writes a non-finite float as
``null``. ``model.temperature: .nan`` or an ``extensions`` value of ``.inf`` therefore
registered, and the stored spec (and its ``spec_sha256``) said something other than what
the author wrote — contradicting the "kept verbatim" promise on ``extensions``. Such a
value is now a validation error naming the field.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.spec.validator import SpecValidationError, validate_spec

_AGENT = """\
novafabric_spec_version: "1"
asset_type: agent
name: triage
version: 1.0.0
spec:
  model:
    provider: anthropic
    name: claude
    temperature: {temperature}
  tools: []
  prompts: {prompts}
  policies: []
  evals: [triage-suite]
"""

_TOOL = """\
novafabric_spec_version: "1"
asset_type: tool
name: search
version: 1.0.0
extensions:
  com.example.limits: {value}
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "spec.yaml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("value", [".nan", ".inf", "-.inf"])
def test_a_non_finite_temperature_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(SpecValidationError, match="temperature"):
        validate_spec(_write(tmp_path, _AGENT.format(temperature=value, prompts="{}")))


@pytest.mark.parametrize("value", [".nan", ".inf", "[1, {deep: [.nan]}]"])
def test_a_non_finite_extension_value_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(SpecValidationError, match="extensions"):
        validate_spec(_write(tmp_path, _TOOL.format(value=value)))


def test_a_non_finite_value_in_agent_prompts_is_refused(tmp_path: Path) -> None:
    text = _AGENT.format(temperature="0.2", prompts="{system: {weight: .nan}}")

    with pytest.raises(SpecValidationError, match="prompts"):
        validate_spec(_write(tmp_path, text))


def test_finite_values_still_validate_and_survive_the_dump(tmp_path: Path) -> None:
    agent = validate_spec(_write(tmp_path, _AGENT.format(temperature="0.0", prompts="{}")))
    assert agent.spec.model.temperature == 0.0  # type: ignore[attr-defined]

    tool = validate_spec(_write(tmp_path, _TOOL.format(value="[1.5, {deep: [2]}]")))
    assert '"com.example.limits":[1.5,{"deep":[2]}]' in tool.model_dump_json()


def test_a_self_referencing_extension_does_not_recurse_forever(tmp_path: Path) -> None:
    # A YAML alias can make a list contain itself; the walk visits it once.
    text = _TOOL.format(value="&loop [1, *loop]")

    try:
        validate_spec(_write(tmp_path, text))
    except SpecValidationError:
        pass  # refusing it for another reason is fine; a RecursionError is not
