"""The promotion dossier lists what is missing or unverified and changes nothing."""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from novafabric.capture.finalize import evidence_digests
from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.experiment import (
    DatasetRef,
    Experiment,
    ExperimentTarget,
    ItemRun,
    TargetKind,
    finalize_experiment,
    load_experiment,
    save_experiment,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    import_langfuse_scores,
    map_langfuse_scores,
)
from novafabric.interop.mlflow_registry_attest import attest_model_version
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage._writer import LineageWriter
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.capsule_digest import capsule_content_digest
from novafabric.promote.dossier import NOT_ASSESSED, build_dossier
from novafabric.promote.dossier_records import SignalCounts
from novafabric.promote.dossier_signals import EvaluationQuery, ModelVersionQuery
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    PromoteTrust,
    build_approval_predicate,
    build_bypass_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.registry.service import get_asset, register_asset
from novafabric.spec.validator import validate_spec
from novafabric.trust.novaseal import KeyConfig, NovaSeal

FIXTURE_KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
DIGEST = "sha256:" + "7" * 64
TRUST = PromoteTrust((), insecure_self_signed=True)


def _score(value: bool, source: ScoreSource = ScoreSource.CODE, evaluator: str = "ev") -> Score:
    return Score(
        subject=DIGEST,
        name="exact_match" if source is ScoreSource.CODE else "safe_to_release",
        value=value,
        value_type=ScoreValueType.BOOLEAN,
        source=source,
        evaluator_id=evaluator,
        eval_card_digest=DIGEST,
    )


def _sealed(
    tmp_path: Path,
    run_id: str,
    model: str,
    scores: tuple[Score, ...] = (),
    records: dict[str, list[dict[str, Any]]] | None = None,
    signer: str = "proposer",
) -> Path:
    capsule = tmp_path / run_id
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text(json.dumps({"gen_ai.request.model": model}) + "\n")
    for score in scores:
        append_score(capsule / SCORES_FILENAME, score)
    for name, lines in (records or {}).items():
        (capsule / name).write_text("".join(json.dumps(line) + "\n" for line in lines))
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "status": "success",
        "evidence_digests": evidence_digests(capsule),
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    config = KeyConfig(
        profile="local",
        key_path=str(FIXTURE_KEYS / f"{signer}.pem"),
        cert_path=str(FIXTURE_KEYS / f"{signer}_cert.pem"),
    )
    with NovaSeal(config=config, tsa_url="", db_path=str(tmp_path / "log.db")) as sealer:
        bundle = sealer.seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    return capsule


def _approve(
    tmp_path: Path, capsule: Path, decision: str = "approved"
) -> tuple[PolicyStore, PromoteBundleStore]:
    policy_store = PolicyStore(tmp_path / "policy.db")
    bundle_store = PromoteBundleStore(tmp_path / "data")
    version = str(policy_store.put(json.dumps(build_policy_predicate(["proposer"], ["approver"]))))
    proposal = sign_promote_envelope(
        json.dumps(
            build_proposal_predicate(
                capsule_id=capsule.name,
                capsule_digest_hex=capsule_content_digest(capsule),
                target_env="staging",
                justification="Ready after the full review cycle.",
                proposer_subject="proposer",
                policy_version=version,
            )
        ).encode(),
        PROPOSAL_PAYLOAD_TYPE,
        FIXTURE_KEYS / "proposer.pem",
        FIXTURE_KEYS / "proposer_cert.pem",
    )
    proposal_uuid = bundle_store.put_proposal(capsule.name, proposal)
    time.sleep(0.05)
    approval = sign_promote_envelope(
        json.dumps(build_approval_predicate(proposal, decision, "approver")).encode(),
        APPROVAL_PAYLOAD_TYPE,
        FIXTURE_KEYS / "approver.pem",
        FIXTURE_KEYS / "approver_cert.pem",
    )
    bundle_store.put_approval(capsule.name, approval, proposal_uuid)
    return policy_store, bundle_store


def _files(*roots: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}


def test_a_sealed_approved_candidate_is_reported_and_nothing_changes(tmp_path: Path) -> None:
    baseline = _sealed(tmp_path, "run-base", "m1")
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy, bundles = _approve(tmp_path, candidate)
    before = _files(baseline, candidate, tmp_path / "data")

    dossier = build_dossier(
        candidate, baseline, policy_store=policy, bundle_store=bundles, trust=TRUST
    )

    assert dossier.candidate.verification == "verified", dossier.candidate.errors
    assert dossier.baseline is not None and dossier.baseline.verification == "verified"
    assert (dossier.approval.status, dossier.approval.approver) == ("approved", "approver")
    assert dossier.diff.status == "compared"
    assert dossier.diff.summary["changed"] == 1
    # Self-signed signers are reported, never silently accepted.
    assert "candidate: not anchored: identity-self-asserted" in dossier.gaps
    assert any("self-asserted (no trust root)" in gap for gap in dossier.gaps)
    assert dossier.not_assessed == NOT_ASSESSED
    json.dumps(dossier.as_dict())
    assert _files(baseline, candidate, tmp_path / "data") == before


def test_missing_and_tampered_evidence_is_listed_and_nothing_passes(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy, bundles = _approve(tmp_path, candidate)
    (candidate / "model-calls.jsonl").write_text('{"model": "swapped"}\n')

    dossier = build_dossier(candidate, policy_store=policy, bundle_store=bundles, trust=TRUST)

    assert dossier.candidate.verification == "failed"
    assert dossier.baseline is None
    assert dossier.diff.status == "not_compared"
    assert any(gap.startswith("candidate: failed") for gap in dossier.gaps)
    assert any(gap.startswith("baseline: none") for gap in dossier.gaps)

    baseline = _sealed(tmp_path, "run-base", "m1")
    against = build_dossier(candidate, baseline, trust=TRUST)
    assert against.diff.status == "not_compared" and against.diff.summary == {}
    assert any(gap.startswith("diff: a capsule is missing or failed") for gap in against.gaps)

    absent = build_dossier(tmp_path / "nowhere", tmp_path / "also-nowhere")
    assert absent.candidate.verification == "missing"
    assert absent.approval.status == "not_checked"
    assert absent.approval.approver is None
    assert absent.diff.status == "not_compared"


def test_an_unsealed_candidate_without_approval_is_listed(tmp_path: Path) -> None:
    candidate = tmp_path / "run-plain"
    candidate.mkdir()
    (candidate / "capsule.yaml").write_text("run_id: run-plain\n")

    dossier = build_dossier(
        candidate,
        policy_store=PolicyStore(tmp_path / "policy.db"),
        bundle_store=PromoteBundleStore(tmp_path / "data"),
        trust=TRUST,
    )

    assert dossier.candidate.verification == "unsealed"
    assert dossier.approval.status == "failed"
    assert dossier.approval.approver is None


RULES = "risk policy and tool behaviour rules"
#: Enough all-pass pairs for the gate to decide.
ITEMS = 12


def _experiment(
    tmp_path: Path, tag: str, *, passes: bool = True, foreign: int = 0, imported: int = 0
) -> tuple[Path, str]:
    """A finalized experiment of sealed, scored capsules: its first capsule and its record.

    Another signer sealed the last *foreign* of them; the first *imported* scores came from
    another tool.
    """
    runs = []
    for index in range(ITEMS):
        score = _score(passes)
        if index < imported:
            score = score.model_copy(update={"external_ref": f"langfuse:s{index}"})
        signer = "approver" if index >= ITEMS - foreign else "proposer"
        capsule = _sealed(tmp_path, f"{tag}-{index}", tag, (score,), signer=signer)
        runs.append(
            ItemRun(item_id=f"i{index}", capsule_ref=str(capsule), score_ids=[score.score_id])
        )
    experiment = Experiment(
        dataset_ref=DatasetRef(name="ds", version="1", dataset_hash=DIGEST, split_hash=DIGEST),
        target=ExperimentTarget(kind=TargetKind.AGENT, ref=f"agent@{tag}"),
        runs=runs,
        aggregate=[],
        status="running",
    )
    path = save_experiment(finalize_experiment(experiment), tmp_path / "experiments")
    return tmp_path / f"{tag}-0", str(path)


def _evaluation(baseline: str, candidate: str) -> EvaluationQuery:
    return EvaluationQuery(baseline, candidate, "exact_match", "higher-better")


def _statement(tmp_path: Path, capsule: Path, version: str = "3") -> ModelVersionQuery:
    private, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(private)
    entry = SimpleNamespace(
        name="fraud", version=version, run_id="b" * 32, status="READY",
        creation_timestamp=1_700_000_000_123,
    )
    client = SimpleNamespace(
        _registry_uri="http://127.0.0.1:5000", get_model_version=lambda name, version: entry
    )
    envelope = attest_model_version(capsule, "fraud", version, signer=signer, client=client)
    return ModelVersionQuery("fraud", "3", envelope, signer.public_pem)


def test_joined_signals_leave_the_list_but_tool_rules_stay_unassessed(tmp_path: Path) -> None:
    baseline, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand")
    policy, bundles = _approve(tmp_path, candidate)
    version = _statement(tmp_path, candidate)
    roots = (tmp_path / "data", tmp_path / "experiments", candidate, baseline)
    before = _files(*roots)

    dossier = build_dossier(
        candidate, baseline, policy_store=policy, bundle_store=bundles, trust=TRUST,
        model_version=version, evaluation=_evaluation(base, cand), data_dir=tmp_path / "scores",
    )

    assert dossier.evaluation.status == "PASS_CANDIDATE", dossier.evaluation
    assert dossier.evaluation.items == ITEMS
    assert (dossier.model_version.status, dossier.model_version.version) == ("signed_claim", "3")
    assert dossier.approval.approver == "approver"
    assert dossier.human_review.status == "none"
    # Every other signal is good, and the tool rules are still said to be unassessed.
    assert dossier.not_assessed == (
        "human review scores", "tool call schemas", "prompt and model lineage", RULES,
    )
    assert dossier.evaluation.counts == SignalCounts(passed=ITEMS)
    assert any("the weights are not identified" in gap for gap in dossier.gaps)
    json.dumps(dossier.as_dict())
    assert _files(*roots) == before
    assert not (tmp_path / "scores").exists()


def test_scores_never_cover_for_another_capsule_an_alteration_or_a_regression(
    tmp_path: Path,
) -> None:
    baseline, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand")
    _, worse = _experiment(tmp_path, "worse", passes=False)

    other = build_dossier(baseline, trust=TRUST, evaluation=_evaluation(base, cand))
    assert other.evaluation.status == "not_checked"
    assert "evaluation results" in other.not_assessed
    assert any("does not include the candidate capsule" in gap for gap in other.gaps)

    regressed = build_dossier(tmp_path / "worse-0", trust=TRUST, evaluation=_evaluation(base, worse))
    assert regressed.evaluation.status == "FAIL"
    assert "regression" in regressed.evaluation.findings
    assert regressed.evaluation.counts == SignalCounts(failed=ITEMS)
    assert any(gap.startswith("evaluation: FAIL") for gap in regressed.gaps)

    mixed = build_dossier(
        candidate, candidate, trust=TRUST, evaluation=_evaluation(base, cand)
    )
    assert any("does not include the baseline capsule" in gap for gap in mixed.gaps)

    # An anchor the seal does not chain to: the gate alone would still pass the scores.
    private_ca = FIXTURE_KEYS / "approver_cert.pem"
    unanchored = build_dossier(
        candidate, trust=TRUST, ca_bundle=private_ca, evaluation=_evaluation(base, cand)
    )
    assert unanchored.candidate.verification == "failed"
    assert unanchored.evaluation.status == "UNKNOWN"
    assert unanchored.evaluation.counts == SignalCounts(unevaluable=ITEMS)
    assert "evaluation results" in unanchored.not_assessed

    shutil.rmtree(tmp_path / "cand-5")
    missing = build_dossier(candidate, trust=TRUST, evaluation=_evaluation(base, cand))
    assert missing.evaluation.status == "UNKNOWN"
    assert missing.evaluation.counts == SignalCounts(passed=ITEMS - 1, missing=1)
    assert "evaluation results" in missing.not_assessed

    (candidate / "model-calls.jsonl").write_text('{"model": "swapped"}\n')
    altered = build_dossier(candidate, trust=TRUST, evaluation=_evaluation(base, cand))
    assert altered.evaluation.status == "FAIL"
    assert altered.evaluation.counts == SignalCounts(
        passed=ITEMS - 2, unevaluable=1, missing=1
    )


@pytest.mark.parametrize("passes", [True, False])
def test_every_item_is_held_to_the_callers_trust_anchors(tmp_path: Path, passes: bool) -> None:
    _, base = _experiment(tmp_path, "base")
    good, trusted = _experiment(tmp_path, "good", passes=passes)
    candidate, mixed = _experiment(tmp_path, "mixed", passes=passes, foreign=ITEMS - 1)
    anchor = FIXTURE_KEYS / "proposer_cert.pem"
    outcome = "passed" if passes else "failed"

    known = build_dossier(
        good, trust=TRUST, ca_bundle=anchor, evaluation=_evaluation(base, trusted)
    )
    assert known.evaluation.status == ("PASS_CANDIDATE" if passes else "FAIL"), known.gaps
    assert known.evaluation.counts == SignalCounts(**{outcome: ITEMS})

    dossier = build_dossier(
        candidate, trust=TRUST, ca_bundle=anchor, evaluation=_evaluation(base, mixed)
    )
    assert dossier.candidate.verification == "verified", dossier.candidate.errors
    assert dossier.evaluation.status != "PASS_CANDIDATE"
    assert "capsule_not_verified" in dossier.evaluation.findings
    assert dossier.evaluation.counts == SignalCounts(
        **{outcome: 1, "unevaluable": ITEMS - 1}
    )
    if passes:
        assert "evaluation results" in dossier.not_assessed
        assert "evaluation: UNKNOWN: capsule_not_verified" in dossier.gaps


def test_a_score_listed_for_two_items_counts_for_neither(tmp_path: Path) -> None:
    _, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand")
    runs = load_experiment(cand).runs
    copy = shutil.copytree(candidate, tmp_path / "copy")
    runs[1] = runs[0].model_copy(update={"item_id": "i1", "capsule_ref": str(copy)})
    record = Experiment(
        dataset_ref=load_experiment(cand).dataset_ref,
        target=ExperimentTarget(kind=TargetKind.AGENT, ref="agent@copied"),
        runs=runs,
        aggregate=[],
        status="running",
    )
    path = save_experiment(finalize_experiment(record), tmp_path / "experiments")

    dossier = build_dossier(candidate, trust=TRUST, evaluation=_evaluation(base, str(path)))
    assert dossier.evaluation.status == "UNKNOWN"
    assert dossier.evaluation.findings == ("score_repeated",)
    assert dossier.evaluation.counts == SignalCounts(passed=ITEMS - 2, unevaluable=2)


@pytest.mark.parametrize("case", ["absent", "other_version", "other_capsule", "other_key", "junk"])
def test_a_model_version_counts_only_with_a_matching_statement(
    tmp_path: Path, case: str
) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    signed = _statement(tmp_path, candidate, "4" if case == "other_version" else "3")
    envelope, key = signed.envelope, signed.public_pem
    if case == "absent":
        envelope = None
    elif case == "other_capsule":
        candidate = _sealed(tmp_path, "run-other", "m3")
    elif case == "other_key":
        key = generate_keypair(tmp_path / "other")[1].read_bytes()
    elif case == "junk":
        envelope = {"payloadType": 1}

    dossier = build_dossier(
        candidate, trust=TRUST, model_version=ModelVersionQuery("fraud", "3", envelope, key)
    )

    expected = "not_checked" if case == "absent" else "failed"
    assert dossier.model_version.status == expected, dossier.model_version
    assert "registry model version" in dossier.not_assessed
    assert any(gap.startswith("model version: ") for gap in dossier.gaps)


@pytest.mark.parametrize(
    ("source", "workspace", "expected"),
    [
        (None, None, "signed_claim"),
        ("http://127.0.0.1:5000", None, "signed_claim"),
        ("http://other.example:5000", None, "failed"),
        ("http://127.0.0.1:5000", "team-a", "failed"),
        (None, "team-a", "failed"),
    ],
)
def test_the_statement_must_be_from_the_registry_that_is_expected(
    tmp_path: Path, source: str | None, workspace: str | None, expected: str
) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    query = replace(
        _statement(tmp_path, candidate), registry_source=source, registry_workspace=workspace
    )

    dossier = build_dossier(candidate, trust=TRUST, model_version=query)

    assert dossier.model_version.status == expected, dossier.model_version
    assert dossier.model_version.registry == "http://127.0.0.1:5000"
    assert ("registry model version" in dossier.not_assessed) == (expected == "failed")
    unchecked = any("no expected registry was given" in gap for gap in dossier.gaps)
    assert unchecked == (source is None and expected == "signed_claim")


def test_a_human_objection_is_shown_and_is_not_an_approval(tmp_path: Path) -> None:
    objection = _score(False, ScoreSource.HUMAN, "reviewer:a")
    candidate = _sealed(tmp_path, "run-cand", "m2", (objection, _score(True)))

    dossier = build_dossier(candidate, trust=TRUST, data_dir=tmp_path / "scores")

    (shown,) = dossier.human_review.scores
    assert (shown["metric"], shown["value"], shown["reviewer"]) == (
        "safe_to_release", False, "reviewer:a",
    )
    assert "human review scores" not in dossier.not_assessed
    assert dossier.approval.status == "not_checked" and dossier.approval.approver is None

    (candidate / SCORES_FILENAME).write_text("not json\n")
    unreadable = build_dossier(candidate, trust=TRUST, data_dir=tmp_path / "scores")
    assert unreadable.human_review.status == "unreadable"
    assert "human review scores" in unreadable.not_assessed


def _langfuse_annotation(capsule: Path, scores: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Import one Langfuse annotation of *capsule* the way a user does."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(scores))
    record = {
        "id": "s1",
        "name": "safe_to_release",
        "source": "ANNOTATION",
        "dataType": "BOOLEAN",
        "value": 1,
        "timestamp": "2026-01-02T03:04:05.000Z",
        "traceId": "tr-1",
    }
    mapped = map_langfuse_scores(
        json.dumps([record]).encode(),
        subjects={("trace", "tr-1"): annotation_subject_digest(capsule)},
        evaluators={("safe_to_release", "ANNOTATION"): EvaluatorBinding("reviewers", DIGEST)},
    )
    (imported,) = import_langfuse_scores(capsule, mapped)
    assert imported.status == "imported"


def test_an_imported_annotation_is_shown_but_is_no_recorded_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = _sealed(tmp_path, "01HZY0000000000000000000AA", "m2")
    _langfuse_annotation(candidate, tmp_path / "home", monkeypatch)

    dossier = build_dossier(candidate, trust=TRUST)

    assert dossier.human_review.status == "imported"
    (shown,) = dossier.human_review.scores
    assert (shown["metric"], shown["value"], shown["imported"]) == ("safe_to_release", True, True)
    assert "human review scores" in dossier.not_assessed
    assert (
        "human review: 1 human score(s) were imported from another tool; nothing shows that a "
        "person gave them" in dossier.gaps
    )


def test_a_review_recorded_here_counts_next_to_an_imported_one(tmp_path: Path) -> None:
    own = _score(True, ScoreSource.HUMAN, "reviewer:a")
    other = _score(True, ScoreSource.HUMAN, "mlflow:human:x").model_copy(
        update={"external_ref": "mlflow:tr-1/a-1"}
    )
    candidate = _sealed(tmp_path, "run-cand", "m2", (own, other))

    dossier = build_dossier(candidate, trust=TRUST, data_dir=tmp_path / "scores")

    assert dossier.human_review.status == "recorded"
    assert [s["imported"] for s in dossier.human_review.scores] == [False, True]
    assert "human review scores" not in dossier.not_assessed
    assert any("1 human score(s) were imported" in gap for gap in dossier.gaps)


def test_a_signed_rejection_names_no_approver(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy, bundles = _approve(tmp_path, candidate, "rejected")

    dossier = build_dossier(candidate, policy_store=policy, bundle_store=bundles, trust=TRUST)

    assert dossier.approval.status == "failed" and dossier.approval.approver is None
    assert "rejected" in dossier.approval.message


def _call(tool: str = "search", status: str = "success", **fields: Any) -> dict[str, Any]:
    return {"tool_name": tool, "status": status, **fields}


def _checked(arguments: bool | None, result: bool | None) -> dict[str, Any]:
    return _call(
        arguments_schema_ref="a.json",
        result_schema_ref="r.json",
        schema_validation={"arguments_valid": arguments, "result_valid": result},
    )


def _permission(decision: str, tool: str = "search", **fields: Any) -> dict[str, Any]:
    return {
        "capsule_id": "run-cand",
        "event_id": "e",
        "tool_name": tool,
        "tool_id": tool,
        "policy_id": "p",
        "permission_level": "execute",
        "decision": decision,
        "authorising_identity": "svc",
        "human_approval_required": False,
        "decision_latency_ms": 1,
        "capsule_timestamp_utc": "2027-01-03T00:00:00Z",
        **fields,
    }


def test_tool_schema_counts_never_fold_an_undecided_check(tmp_path: Path) -> None:
    calls = [_checked(True, True), _checked(True, None), _checked(False, True), _call()]
    candidate = _sealed(tmp_path, "run-cand", "m2", records={"tool-calls.jsonl": calls})
    dossier = build_dossier(candidate, trust=TRUST)
    assert dossier.tool_schemas.counts == SignalCounts(4, 1, 1, 2)
    assert dossier.tool_schemas.status == "incomplete"
    assert "tool call schemas" in dossier.not_assessed
    assert "tool schemas: 1 failed" in dossier.gaps

    # Complete records leave the list even when one is bad: it is a gap, not unassessed.
    whole = _sealed(
        tmp_path, "run-whole", "m2",
        records={"tool-calls.jsonl": [_checked(True, True), _checked(False, True)]},
    )
    complete = build_dossier(whole, trust=TRUST)
    assert complete.tool_schemas.status == "recorded"
    assert "tool call schemas" not in complete.not_assessed
    assert "tool schemas: 1 failed" in complete.gaps
    assert RULES in complete.not_assessed

    (whole / "tool-calls.jsonl").write_text(json.dumps(_checked(True, True)) + "\n")
    edited = build_dossier(whole, trust=TRUST)
    assert edited.tool_schemas.status == "unverified"
    assert "tool call schemas" in edited.not_assessed


def test_permission_decisions_show_refusals_and_never_clear_the_rules(tmp_path: Path) -> None:
    allowed = [_permission("allowed")]
    clean = _sealed(
        tmp_path, "run-cand", "m2",
        records={"tool-calls.jsonl": [_call()], "tool-permission-events.jsonl": allowed},
    )
    dossier = build_dossier(clean, trust=TRUST)
    assert dossier.tool_permissions.status == "recorded"
    assert dossier.tool_permissions.counts == SignalCounts(passed=1)
    assert RULES in dossier.not_assessed

    other = tmp_path / "other"
    other.mkdir()
    events = [
        _permission("allowed"),
        _permission("denied", "delete"),
        _permission("allowed", "pay", human_approval_required=True, human_approval_obtained=False),
        _permission("escalated_to_human", "mail", human_approval_required=True),
        _permission("allowed", capsule_id="another-run"),
        {"decision": "allowed"},
    ]
    # `delete` ran although it was refused, and `search` ran once more than was allowed.
    calls = [_call(), _call(), _call("delete"), _call("pay"), _call("mail")]
    mixed = _sealed(
        other, "run-cand", "m2",
        records={"tool-calls.jsonl": calls, "tool-permission-events.jsonl": events},
    )
    result = build_dossier(mixed, trust=TRUST)
    assert result.tool_permissions.counts == SignalCounts(1, 2, 3, 2)
    assert result.tool_permissions.status == "incomplete"
    assert "tool permissions: 2 failed" in result.gaps


def test_records_added_after_sealing_are_unverified(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    (candidate / "tool-permission-events.jsonl").write_text(
        json.dumps(_permission("allowed")) + "\n"
    )
    dossier = build_dossier(candidate, trust=TRUST)
    assert dossier.candidate.verification == "verified", dossier.candidate.errors
    assert dossier.tool_permissions.status == "unverified"
    assert "tool permissions: no verified seal covers these records" in dossier.gaps


def test_lineage_compares_declared_inputs_with_the_store(tmp_path: Path) -> None:
    prompt = {"asset_ref": "greet@2", "registry": "local", "status_at_consumption": "production"}
    unresolved = {"requested_ref": "prompt:x@champion", "resolved_version": "unknown"}
    candidate = _sealed(
        tmp_path, "run-cand", "m2", records={"assets.jsonl": [prompt, unresolved]}
    )
    before = _files(candidate)
    no_store = build_dossier(candidate, trust=TRUST)
    assert (no_store.lineage.status, no_store.lineage.counts) == ("not_checked", None)
    shown = ({"asset": "local:greet@2", "status_at_use": "production"},)
    assert no_store.lineage.inputs == shown

    with LineageStore(tmp_path / "registry.db") as store:
        absent = build_dossier(candidate, trust=TRUST, lineage_store=store)
        assert absent.lineage.counts == SignalCounts(unevaluable=1, missing=1)

        for edge in LineageWriter(candidate, "run-cand").infer():
            store.insert_edge(edge)
        held = build_dossier(candidate, trust=TRUST, lineage_store=store)
        assert held.lineage.counts == SignalCounts(passed=1, unevaluable=1)
        assert held.lineage.status == "incomplete"

        store.insert_edge(
            LineageEdge(
                edge_type="consumed",
                source={"kind": "run", "run_id": "run-cand"},
                target={"kind": "asset", "asset_ref": "greet@3", "registry": "local"},
                confidence="observed",
                capsule_run_id="run-cand",
            )
        )
        extra = build_dossier(candidate, trust=TRUST, lineage_store=store)
        assert extra.lineage.counts == SignalCounts(1, 1, 1, 0)
        json.dumps(extra.as_dict())
    assert "prompt and model lineage" in extra.not_assessed
    assert _files(candidate) == before


def test_unreadable_tool_records_are_not_read_as_none(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    (tmp_path / "elsewhere").write_text("{}\n")
    for name in ("tool-calls.jsonl", "assets.jsonl"):
        (candidate / name).symlink_to(tmp_path / "elsewhere")
    dossier = build_dossier(candidate, trust=TRUST)
    assert dossier.tool_schemas.status == "unreadable"
    assert dossier.tool_permissions.status == "unreadable"
    assert dossier.lineage.status == "unreadable"


def test_unanchored_items_are_counted_in_the_gaps(tmp_path: Path) -> None:
    baseline, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand")
    evaluation = _evaluation(base, cand)
    gap = f"evaluation: {2 * ITEMS} item capsule(s) not anchored: identity-self-asserted"
    loose = build_dossier(candidate, baseline, trust=TRUST, evaluation=evaluation)
    assert gap in loose.gaps
    assert loose.evaluation.status == "PASS_CANDIDATE"
    anchored = build_dossier(
        candidate, baseline, trust=TRUST, evaluation=evaluation,
        ca_bundle=FIXTURE_KEYS / "proposer_cert.pem",
    )
    assert not any("identity-self-asserted" in gap for gap in anchored.gaps)


def test_accepted_imported_evaluation_scores_are_a_gap(tmp_path: Path) -> None:
    baseline, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand", imported=2)
    query = _evaluation(base, cand)

    refused = build_dossier(candidate, baseline, trust=TRUST, evaluation=query)
    assert (refused.evaluation.status, refused.evaluation.findings) == (
        "UNKNOWN", ("score_imported",)
    )
    assert refused.evaluation.counts == SignalCounts(passed=ITEMS - 2, unevaluable=2)

    accepted = build_dossier(
        candidate, baseline, trust=TRUST, evaluation=replace(query, accept_imported_scores=True)
    )
    assert accepted.evaluation.status == "PASS_CANDIDATE"
    assert "evaluation: 2 imported score(s) were accepted" in accepted.gaps


def test_an_expected_database_kind_does_not_check_the_registry(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    private, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(private)
    entry = SimpleNamespace(
        name="fraud", version="3", run_id="b" * 32, status="READY",
        creation_timestamp=1_700_000_000_123,
    )
    client = SimpleNamespace(
        _registry_uri="sqlite:////srv/a.db", get_model_version=lambda name, version: entry
    )
    envelope = attest_model_version(candidate, "fraud", "3", signer=signer, client=client)
    query = ModelVersionQuery(
        "fraud", "3", envelope, signer.public_pem, registry_source="sqlite:"
    )

    dossier = build_dossier(candidate, trust=TRUST, model_version=query)

    assert dossier.model_version.status == "signed_claim", dossier.model_version
    assert any("names no single registry" in gap for gap in dossier.gaps)


def test_a_bypass_is_an_override_that_names_no_approver(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy = PolicyStore(tmp_path / "policy.db")
    policy.put(json.dumps(build_policy_predicate(["proposer"], ["approver"])))
    bundles = PromoteBundleStore(tmp_path / "data")
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    predicate = build_bypass_predicate(
        candidate.name, capsule_content_digest(candidate), "staging",
        "Incident hotfix, reviewed afterwards.", "approver", until, [],
    )
    envelope = sign_promote_envelope(
        json.dumps(predicate).encode(),
        BYPASS_PAYLOAD_TYPE,
        FIXTURE_KEYS / "approver.pem",
        FIXTURE_KEYS / "approver_cert.pem",
    )
    bundles.put_bypass(candidate.name, envelope, until)

    dossier = build_dossier(candidate, policy_store=policy, bundle_store=bundles, trust=TRUST)

    assert dossier.approval.status == "bypassed", dossier.approval.message
    assert dossier.approval.approver is None
    assert "approval: nobody approved; a bypass skipped the maker-checker checks" in dossier.gaps


def test_an_approval_over_a_failed_evaluation_shows_both(tmp_path: Path) -> None:
    _, base = _experiment(tmp_path, "base")
    candidate, worse = _experiment(tmp_path, "worse", passes=False)
    policy, bundles = _approve(tmp_path, candidate)

    dossier = build_dossier(
        candidate, policy_store=policy, bundle_store=bundles, trust=TRUST,
        evaluation=_evaluation(base, worse),
    )

    assert (dossier.approval.status, dossier.approval.approver) == ("approved", "approver")
    assert dossier.evaluation.status == "FAIL"
    assert any(gap.startswith("evaluation: FAIL") for gap in dossier.gaps)
    # The approver's reason stays in the signed record; the dossier is unsigned.
    assert "Ready after the full review cycle." not in json.dumps(dossier.as_dict())


def test_a_dossier_that_finds_everything_in_order_moves_no_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Where the registry is written when no path is given: a transition would land here.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    spec_path = Path(__file__).parents[1] / "fixtures" / "valid_agent.yaml"
    spec = validate_spec(spec_path)
    registered = register_asset(spec, spec_path)
    baseline, base = _experiment(tmp_path, "base")
    candidate, cand = _experiment(tmp_path, "cand")
    policy, bundles = _approve(tmp_path, candidate)
    before = _files(tmp_path / "home", tmp_path / "data")

    dossier = build_dossier(
        candidate, baseline, policy_store=policy, bundle_store=bundles, trust=TRUST,
        model_version=_statement(tmp_path, candidate), evaluation=_evaluation(base, cand),
    )

    assert dossier.approval.status == "approved"
    assert dossier.evaluation.status == "PASS_CANDIDATE", dossier.evaluation
    after = get_asset(registered["name"], registered["version"])
    assert (registered["status"], after["status"]) == ("development", "development")
    assert _files(tmp_path / "home", tmp_path / "data") == before
