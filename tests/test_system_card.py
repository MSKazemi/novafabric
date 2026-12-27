"""Tests for the auto-generated SEALED system/audit card (ADR-0085, gap-014).

The card is generated from capsule + eval + lineage facts and sealed via the
existing DSSE/Ed25519 path (no new crypto). It must verify with the existing
verifier.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance import _card_scores
from novafabric.compliance.system_card import (
    SYSTEM_CARD_PREDICATE_TYPE,
    SystemCardError,
    SystemCardGenerator,
)
from novafabric.eval.scores import Score, append_score
from novafabric.evidence.intoto import dsse_verify
from novafabric.evidence.signing import (
    LocalSigner,
    generate_keypair,
    verify_with_pem,
)


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    cap = tmp_path / "01HCAPSULE000000000000000"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": "run-abc-123",
                "model": "claude-sonnet-4-6",
                "provider": "anthropic",
                "model_version": "2026-05-01",
            }
        )
    )
    (cap / "eval_result.json").write_text(
        json.dumps(
            {
                "suite_id": "gaia-level-1",
                "passed": True,
                "metrics": [{"name": "accuracy", "value": 0.72}],
            }
        )
    )
    (cap / "lineage.jsonl").write_text(
        '{"from":"a","to":"b"}\n{"from":"b","to":"c"}\n'
    )
    return cap


@pytest.fixture
def signer(tmp_path: Path) -> LocalSigner:
    priv_path, _pub = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv_path)


def test_card_contains_capsule_facts(capsule_dir: Path) -> None:
    card = SystemCardGenerator().build_card(capsule_dir)
    assert card["run_id"] == "run-abc-123"
    assert card["model"]["name"] == "claude-sonnet-4-6"
    assert card["model"]["provider"] == "anthropic"
    assert card["model"]["version"] == "2026-05-01"


def test_card_contains_eval_facts(capsule_dir: Path) -> None:
    card = SystemCardGenerator().build_card(capsule_dir)
    assert card["evaluation"]["passed"] is True
    assert card["evaluation"]["suite_id"] == "gaia-level-1"


def test_card_contains_lineage_facts(capsule_dir: Path) -> None:
    card = SystemCardGenerator().build_card(capsule_dir)
    assert card["lineage"]["edge_count"] == 2


def test_card_is_generated_not_hand_written(capsule_dir: Path) -> None:
    # Every card records that it was machine-generated from facts.
    card = SystemCardGenerator().build_card(capsule_dir)
    assert card["generated_by"]["tool"] == "novafabric"
    assert "generated_at" in card


def test_seal_produces_dsse_envelope(capsule_dir: Path, signer: LocalSigner) -> None:
    gen = SystemCardGenerator()
    envelope = gen.seal_card(gen.build_card(capsule_dir), signer)
    assert envelope["payloadType"] == "application/vnd.in-toto+json"
    assert envelope["signatures"][0]["keyid"] == signer.keyid


def test_sealed_card_verifies_with_existing_verifier(
    capsule_dir: Path, signer: LocalSigner
) -> None:
    gen = SystemCardGenerator()
    envelope = gen.seal_card(gen.build_card(capsule_dir), signer)

    statement = dsse_verify(
        envelope,
        lambda pae, sig: verify_with_pem(signer.public_pem, pae, sig),
    )
    assert statement["predicateType"] == SYSTEM_CARD_PREDICATE_TYPE
    assert statement["predicate"]["run_id"] == "run-abc-123"
    assert statement["predicate"]["evaluation"]["passed"] is True


def test_tampered_card_fails_verification(
    capsule_dir: Path, signer: LocalSigner
) -> None:
    gen = SystemCardGenerator()
    envelope = gen.seal_card(gen.build_card(capsule_dir), signer)

    # Tamper with the payload after signing.
    tampered = json.loads(base64.b64decode(envelope["payload"]))
    tampered["predicate"]["run_id"] = "EVIL"
    envelope["payload"] = base64.b64encode(
        json.dumps(tampered).encode()
    ).decode()

    with pytest.raises(ValueError):
        dsse_verify(
            envelope,
            lambda pae, sig: verify_with_pem(signer.public_pem, pae, sig),
        )


def test_card_handles_missing_optional_files(
    tmp_path: Path, signer: LocalSigner
) -> None:
    cap = tmp_path / "minimal"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "r1", "model": "m"}))

    gen = SystemCardGenerator()
    card = gen.build_card(cap)
    assert card["run_id"] == "r1"
    assert card["evaluation"] is None
    assert card["lineage"]["edge_count"] == 0
    # Still seals + verifies even with no eval/lineage.
    envelope = gen.seal_card(card, signer)
    statement = dsse_verify(
        envelope,
        lambda pae, sig: verify_with_pem(signer.public_pem, pae, sig),
    )
    assert statement["predicate"]["run_id"] == "r1"


# ── review compliance-privacy-23 ────────────────────────────────────────────


def test_the_model_is_read_from_model_calls_when_the_manifest_has_none(tmp_path: Path) -> None:
    cap = tmp_path / "01HCAPSULE000000000000001"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-x"}))
    rows = [
        {"gen_ai.response.model": "claude-sonnet-4-6", "gen_ai.system": "anthropic"},
        {"gen_ai.request.model": "gpt-4o", "gen_ai.system": "openai"},
        {"gen_ai.response.model": "claude-sonnet-4-6", "gen_ai.system": "anthropic"},
    ]
    (cap / "model-calls.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    card = SystemCardGenerator().build_card(cap)

    assert card["model"]["models"] == ["claude-sonnet-4-6", "gpt-4o"]
    assert card["model"]["name"] == "claude-sonnet-4-6, gpt-4o"
    assert card["model"]["provider"] == "anthropic, openai"


def test_a_run_with_no_model_calls_still_says_unknown(tmp_path: Path) -> None:
    cap = tmp_path / "01HCAPSULE000000000000002"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-y"}))
    card = SystemCardGenerator().build_card(cap)
    assert card["model"]["name"] == "unknown" and card["model"]["models"] == []


def test_a_capsule_without_a_manifest_is_refused_not_signed_as_run_unknown(tmp_path: Path) -> None:
    cap = tmp_path / "01HCAPSULE000000000000003"
    cap.mkdir()
    with pytest.raises(SystemCardError, match="capsule.yaml"):
        SystemCardGenerator().build_card(cap)


# ── a corrupt input is not an absent one ────────────────────────────────────


def _cap_with(tmp_path: Path, *, manifest: str, eval_result: str | None = None) -> Path:
    cap = tmp_path / "01HCAPSULE000000000000004"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(manifest)
    if eval_result is not None:
        (cap / "eval_result.json").write_text(eval_result)
    return cap


@pytest.mark.parametrize("body", ["{not json", "", "[1, 2]", '"passed"', "null"])
def test_a_corrupt_eval_result_is_refused_not_signed_as_no_evaluation(
    tmp_path: Path, body: str
) -> None:
    cap = _cap_with(tmp_path, manifest=yaml.safe_dump({"run_id": "r"}), eval_result=body)
    with pytest.raises(SystemCardError, match="eval_result.json"):
        SystemCardGenerator().build_card(cap)


@pytest.mark.parametrize("body", ["", "- a\n- b\n", "just a string\n", "key: [unclosed\n"])
def test_a_manifest_that_is_not_a_mapping_is_refused_not_signed_as_run_unknown(
    tmp_path: Path, body: str
) -> None:
    cap = _cap_with(tmp_path, manifest=body)
    with pytest.raises(SystemCardError, match="capsule.yaml"):
        SystemCardGenerator().build_card(cap)


def test_an_empty_eval_object_is_still_read_as_present(tmp_path: Path) -> None:
    # Edge: "{}" is a valid (if bare) eval result: present, with unknown fields, not None.
    cap = _cap_with(tmp_path, manifest=yaml.safe_dump({"run_id": "r"}), eval_result="{}")
    card = SystemCardGenerator().build_card(cap)
    assert card["evaluation"] is not None
    assert card["evaluation"]["passed"] is None
    assert card["evaluation"]["metrics"] == []


# ── the run's scores ───────────────────────────────────────────────────────


def _score(value: object = False, **extra: object) -> Score:
    kinds = {bool: "boolean", float: "numeric", str: "categorical"}
    fields: dict[str, object] = {
        "subject": "sha256:" + "a" * 64,
        "name": "answer_correct",
        "value": value,
        "value_type": kinds[type(value)],
        "source": "code",
        "evaluator_id": "ci://grader",
        "eval_card_digest": "sha256:" + "b" * 64,
    }
    return Score.model_validate(fields | extra)


def _log(cap: Path, *scores: Score) -> None:
    for score in scores:
        append_score(cap / "scores.jsonl", score)


def test_a_submitted_score_is_in_the_signed_card(capsule_dir: Path, tmp_path: Path) -> None:
    (capsule_dir / "eval_result.json").unlink()
    subject = "sha256:" + hashlib.sha256((capsule_dir / "capsule.yaml").read_bytes()).hexdigest()
    key, _pub = generate_keypair(tmp_path / "cli-keys")
    out = tmp_path / "card.json"
    runner = CliRunner()
    submitted = runner.invoke(
        app,
        [
            "score", "submit", "--capsule", str(capsule_dir), "--name", "answer_correct",
            "--value", "false", "--value-type", "boolean", "--evaluator", "ci://grader",
            "--subject", subject, "--eval-card", "sha256:" + "b" * 64,
        ],
    )
    assert submitted.exit_code == 0, submitted.output
    exported = runner.invoke(
        app, ["export-system-card", str(capsule_dir), "-o", str(out), "--key", str(key)]
    )
    assert exported.exit_code == 0, exported.output

    card = json.loads(base64.b64decode(json.loads(out.read_text())["payload"]))["predicate"]

    assert card["evaluation"] is None  # eval_result.json is what it was: absent
    scores = card["scores"]
    assert scores["effective"] == 1
    assert scores["by_name"][0]["false"] == 1
    assert scores["entries"][0]["value"] is False
    assert scores["entries"][0]["origin"] == "capsule"
    assert scores["entries"][0]["coverage"] == scores["capsule_log"] == "not_covered"


@pytest.mark.parametrize("log", [None, ""])
def test_a_run_with_no_score_reads_as_none(capsule_dir: Path, log: str | None) -> None:
    if log is not None:
        (capsule_dir / "scores.jsonl").write_text(log)
    card = SystemCardGenerator().build_card(capsule_dir)
    assert card["scores"] is None
    assert card["evaluation"]["passed"] is True  # eval_result.json as before


def test_a_withdrawn_score_does_not_count(capsule_dir: Path) -> None:
    first = _score(False)
    _log(capsule_dir, first, _score(False, supersedes=first.score_id, withdrawn=True))

    scores = SystemCardGenerator().build_card(capsule_dir)["scores"]

    assert (scores["effective"], scores["set_aside"]) == (0, 2)
    assert scores["entries"] == [] and scores["by_name"] == []


def test_only_the_correction_of_a_score_is_listed(capsule_dir: Path) -> None:
    first = _score(1.0)
    _log(capsule_dir, first, _score(0.25, supersedes=first.score_id))

    scores = SystemCardGenerator().build_card(capsule_dir)["scores"]

    assert [e["value"] for e in scores["entries"]] == [0.25]
    assert (scores["by_name"][0]["min"], scores["by_name"][0]["max"]) == (0.25, 0.25)


@pytest.mark.parametrize("line", ["{not json", "[1]", '{"name": "secret-text"}'])
def test_a_malformed_score_line_is_refused_without_quoting_it(
    capsule_dir: Path, line: str
) -> None:
    _log(capsule_dir, _score())
    with (capsule_dir / "scores.jsonl").open("a") as handle:
        handle.write(line + "\n")

    with pytest.raises(SystemCardError, match="scores.jsonl line 2") as refused:
        SystemCardGenerator().build_card(capsule_dir)

    assert "secret-text" not in str(refused.value)


def test_a_partial_last_line_is_counted_not_hidden(capsule_dir: Path) -> None:
    _log(capsule_dir, _score())
    with (capsule_dir / "scores.jsonl").open("a") as handle:
        handle.write('{"name": "cut')

    scores = SystemCardGenerator().build_card(capsule_dir)["scores"]

    assert (scores["effective"], scores["partial_records_skipped"]) == (1, 1)


def test_an_unsealed_capsules_digest_list_is_named_as_such(capsule_dir: Path) -> None:
    _log(capsule_dir, _score())
    log = capsule_dir / "scores.jsonl"
    manifest = yaml.safe_load((capsule_dir / "capsule.yaml").read_text())
    manifest["evidence_digests"] = {
        "scores.jsonl": {"sha256": "sha256:" + hashlib.sha256(log.read_bytes()).hexdigest()}
    }
    (capsule_dir / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    def state() -> str:
        return str(SystemCardGenerator().build_card(capsule_dir)["scores"]["capsule_log"])

    assert state() == "listed_digest"
    log.write_text(log.read_text().replace("false", "true"))
    assert state() == "digest_mismatch"
    log.unlink()
    assert state() == "missing"


def test_a_large_score_log_is_cut_and_says_so(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_card_scores, "MAX_LISTED_SCORES", 2)
    monkeypatch.setattr(_card_scores, "MAX_SCORE_NAMES", 1)
    monkeypatch.setattr(_card_scores, "MAX_CATEGORIES", 2)
    values = ["a", "b", "c", "a"]
    _log(capsule_dir, *(_score(v, name="grade") for v in values), _score(False, name="x" * 1000))

    scores = SystemCardGenerator().build_card(capsule_dir)["scores"]

    assert (scores["effective"], scores["not_listed"], scores["not_summarized"]) == (5, 3, 1)
    assert [e["value"] for e in scores["entries"]] == ["a", False]  # the last two
    assert len(scores["entries"][1]["name"]) < 300
    assert scores["by_name"][0]["values"] == {"a": 2, "b": 1}
    assert scores["by_name"][0]["other_values"] == 1


def test_too_many_corrections_are_refused_not_guessed(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_card_scores, "MAX_SUPERSEDED", 1)
    first, second = _score(), _score()
    _log(
        capsule_dir,
        first,
        second,
        _score(True, supersedes=first.score_id),
        _score(True, supersedes=second.score_id),
    )
    with pytest.raises(SystemCardError, match="correct or withdraw"):
        SystemCardGenerator().build_card(capsule_dir)


def test_a_score_line_over_the_limit_is_refused(
    capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_card_scores, "MAX_JSONL_LINE_BYTES", 100)
    _log(capsule_dir, _score())
    with pytest.raises(SystemCardError, match="line 1 is over"):
        SystemCardGenerator().build_card(capsule_dir)
