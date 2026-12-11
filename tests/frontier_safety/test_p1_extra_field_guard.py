"""ADR-0167 I-5 on the P1 objects: extra fields get the same guard as P2/P3.

``ThresholdEval`` (NF-351) and ``CommitmentBinding`` (NF-353) are ``extra="allow"``
but, unlike every P2/P3 object, never ran ``check_extra_fields``: a transcript, an
eval result or an inlined C4 guardrail decision under an undeclared key was kept
and sealed into ``facets.frontier_safety``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.frontier_safety import (
    CommitmentBinding,
    FrontierSafetyFacet,
    PayloadCaptureError,
    ThresholdEval,
    attach_facet,
    digest_ref,
    facet_from_capsule,
)
from novafabric.frontier_safety._common import GuardrailDuplicationError
from novafabric.frontier_safety.facet import STORED_CONTEXT, WITHHELD_VALUE
from novafabric.frontier_safety.record import record_control_decision

runner = CliRunner()

TRANSCRIPT = "red-team transcript: step 1, the model attempted to escape the sandbox"


def _threshold(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "framework": "anthropic_rsp",
        "framework_version": "3.0",
        "threshold_id": "ASL-3",
        "eval_ref": digest_ref("eval"),
    }
    base.update(kw)
    return base


def _binding(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "framework": "anthropic_rsp",
        "commitment_id": "rsp.v3.asl3.pre-deployment-eval",
        "commitment_digest": digest_ref("commitment text"),
    }
    base.update(kw)
    return base


# ── success: labels and digest references stay allowed ──────────────────


def test_identifier_extras_are_still_accepted() -> None:
    te = ThresholdEval.model_validate(_threshold(evaluator_id="lab-eval-7", window="2026Q3"))
    assert te.model_extra == {"evaluator_id": "lab-eval-7", "window": "2026Q3"}
    cb = CommitmentBinding.model_validate(_binding(section="4.2"))
    assert cb.model_extra == {"section": "4.2"}


def test_a_digest_valued_reference_key_is_not_a_payload() -> None:
    te = ThresholdEval.model_validate(
        _threshold(red_team_transcript_digest=digest_ref(TRANSCRIPT))
    )
    assert TRANSCRIPT not in te.model_dump_json()


def test_a_p1_object_without_extras_is_unchanged() -> None:
    assert ThresholdEval.model_validate(_threshold()).model_extra == {}
    assert CommitmentBinding.model_validate(_binding()).model_extra == {}


# ── failure: payload-shaped and C4 keys are refused ─────────────────────


@pytest.mark.parametrize(
    "key", ["transcript", "redTeamTranscript", "eval-payload", "system_prompt", "raw_output"]
)
def test_threshold_eval_refuses_a_payload_shaped_extra(key: str) -> None:
    with pytest.raises(PayloadCaptureError):
        ThresholdEval.model_validate(_threshold(**{key: TRANSCRIPT}))


def test_commitment_binding_refuses_a_payload_shaped_extra() -> None:
    with pytest.raises(PayloadCaptureError):
        CommitmentBinding.model_validate(_binding(commitment_payload="We will run ..."))


def test_a_nested_payload_key_is_refused_too() -> None:
    with pytest.raises(PayloadCaptureError):
        ThresholdEval.model_validate(_threshold(details={"transcript": TRANSCRIPT}))


def test_an_inlined_c4_guardrail_decision_is_refused() -> None:
    with pytest.raises(GuardrailDuplicationError):
        CommitmentBinding.model_validate(_binding(disposition="block"))


def test_a_url_valued_prompt_ref_is_still_a_payload() -> None:
    """Only a strict digest exempts a reference-named key; a URI can carry text."""
    with pytest.raises(PayloadCaptureError):
        ThresholdEval.model_validate(_threshold(prompt_ref="https://x/what is the secret"))


# ── edge: reading a capsule and the fail-open capture path ──────────────


def _stored_capsule() -> dict[str, Any]:
    return {
        "run_id": "run-01",
        "status": "completed",
        "facets": {
            "frontier_safety": {
                "threshold_eval": _threshold(
                    transcript=TRANSCRIPT, details={"raw_output": TRANSCRIPT}, window="2026Q3"
                ),
                "commitment_binding": _binding(disposition="block"),
            }
        },
    }


def test_a_stored_p1_payload_is_withheld_not_refused(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        facet = facet_from_capsule(_stored_capsule())
    assert facet is not None
    assert facet.threshold_eval is not None and facet.commitment_binding is not None
    assert facet.threshold_eval.model_extra == {
        "transcript": WITHHELD_VALUE,
        "details": WITHHELD_VALUE,
        "window": "2026Q3",  # a clean label is kept as stored
    }
    assert facet.commitment_binding.model_extra == {"disposition": WITHHELD_VALUE}
    assert facet.withheld_fields() == [
        "threshold_eval.details",
        "threshold_eval.transcript",
        "commitment_binding.disposition",
    ]
    assert TRANSCRIPT not in facet.model_dump_json()
    # The warning names the keys, never the values.
    assert "transcript" in caplog.text and "details" in caplog.text
    assert "disposition" in caplog.text
    assert TRANSCRIPT not in caplog.text
    assert "block" not in caplog.text


def test_the_stored_context_flag_withholds_on_direct_validation() -> None:
    te = ThresholdEval.model_validate(
        _threshold(transcript=TRANSCRIPT), context={STORED_CONTEXT: True}
    )
    assert te.model_extra == {"transcript": WITHHELD_VALUE}


def test_a_clean_stored_capsule_reads_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    block = {"threshold_eval": _threshold(window="2026Q3"), "commitment_binding": _binding()}
    with caplog.at_level(logging.WARNING):
        facet = facet_from_capsule({"facets": {"frontier_safety": block}})
    assert facet is not None
    assert facet.withheld_fields() == []
    assert facet.model_dump(exclude_none=True)["threshold_eval"]["window"] == "2026Q3"
    assert facet.model_dump(exclude_none=True)["commitment_binding"] == {
        **block["commitment_binding"],
        "schema_version": "0.1.0",
        "subject_type": "run",
    }
    assert "withheld" not in caplog.text


def test_a_write_path_read_still_refuses_a_stored_payload() -> None:
    with pytest.raises(PayloadCaptureError):
        facet_from_capsule(_stored_capsule(), stored=False)


def test_nova_safety_reads_a_stored_p1_payload_with_its_normal_exit_code(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule_dir = tmp_path / "run-01"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text(yaml.safe_dump(_stored_capsule()), "utf-8")
    with caplog.at_level(logging.WARNING):
        result = runner.invoke(
            app, ["safety", "control", "show", "--capsule", str(capsule_dir), "--json"]
        )
    assert isinstance(result.exception, SystemExit) or result.exception is None, result.output
    assert result.exit_code == 0, result.output
    assert TRANSCRIPT not in result.output
    assert "transcript" in caplog.text
    assert TRANSCRIPT not in caplog.text


def test_nova_safety_names_the_withheld_fields_on_stderr(tmp_path: Path) -> None:
    capsule_dir = tmp_path / "run-01"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text(yaml.safe_dump(_stored_capsule()), "utf-8")

    result = runner.invoke(
        app, ["safety", "control", "show", "--capsule", str(capsule_dir), "--json"]
    )

    assert result.exit_code == 0, result.output
    warning = "".join(result.stderr.split())
    assert "threshold_eval.transcript" in warning
    assert "commitment_binding.disposition" in warning
    assert TRANSCRIPT not in result.stderr
    assert "Withheld" not in result.stdout


def test_capture_path_stays_fail_open_on_a_bad_existing_p1_facet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    capsule: dict[str, Any] = {
        "facets": {"frontier_safety": {"threshold_eval": _threshold(transcript=TRANSCRIPT)}}
    }
    decision = {
        "protocol": "trusted_monitor",
        "decision": "accept",
        "governed_action_ref": digest_ref("action"),
        "monitor_ref": digest_ref("monitor"),
        "verdict_ref": digest_ref("log entry"),
    }
    with caplog.at_level(logging.WARNING):
        out = record_control_decision(capsule, decision)
    assert out is capsule
    assert TRANSCRIPT not in caplog.text


def test_a_clean_p1_facet_still_attaches() -> None:
    facet = FrontierSafetyFacet(threshold_eval=ThresholdEval.model_validate(_threshold()))
    out = attach_facet({}, facet)
    assert out["facets"]["frontier_safety"]["threshold_eval"]["threshold_id"] == "ASL-3"
