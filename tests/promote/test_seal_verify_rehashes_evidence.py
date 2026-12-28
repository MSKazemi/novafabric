"""Maker-checker verification reads the evidence files again, not only ``capsule.yaml``.

The proposal signs a digest of ``capsule.yaml``, which only lists the evidence files by
their digests. Nothing read them: an approval passed after outputs were changed and the
trace was deleted, while ``nova verify`` failed the same capsule.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.capsule_digest import capsule_content_digest
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    build_approval_predicate,
    build_bypass_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.promote.verifier import VerifyResult, verify_sod

KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
RUN = "cap-evidence-001"


def _capsule(tmp_path: Path, **extra: Any) -> Path:
    capsule = tmp_path / "caps" / RUN
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text("hello\n")
    (capsule / "trace.jsonl").write_text('{"span": 1}\n')
    manifest: dict[str, Any] = {
        "run_id": RUN,
        "trace_ref": "trace.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",  # no tool was called, so no file
        "evidence_digests": evidence_digests(capsule),
        **extra,
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


def _stores(tmp_path: Path) -> tuple[PolicyStore, PromoteBundleStore]:
    policy = PolicyStore(tmp_path / "merkle.db")
    policy.put(json.dumps(build_policy_predicate(["proposer"], ["approver"])))
    return policy, PromoteBundleStore(tmp_path / "data")


def _approved(tmp_path: Path, capsule: Path) -> tuple[PolicyStore, PromoteBundleStore]:
    policy, bundles = _stores(tmp_path)
    proposal = sign_promote_envelope(
        json.dumps(build_proposal_predicate(
            capsule_id=RUN, capsule_digest_hex=capsule_content_digest(capsule),
            target_env="staging", justification="Ready after the full review cycle.",
            proposer_subject="proposer", policy_version="1",
        )).encode(),
        PROPOSAL_PAYLOAD_TYPE, KEYS / "proposer.pem", KEYS / "proposer_cert.pem",
    )
    proposal_uuid = bundles.put_proposal(RUN, proposal)
    time.sleep(0.05)
    approval = sign_promote_envelope(
        json.dumps(build_approval_predicate(proposal, "approved", "approver")).encode(),
        APPROVAL_PAYLOAD_TYPE, KEYS / "approver.pem", KEYS / "approver_cert.pem",
    )
    bundles.put_approval(RUN, approval, proposal_uuid)
    return policy, bundles


def _verify(tmp_path: Path, capsule: Path) -> VerifyResult:
    policy, bundles = _approved(tmp_path, capsule)
    return verify_sod(RUN, policy, bundles, capsule_dir=capsule)


def test_untouched_evidence_passes_and_is_reported_as_checked(tmp_path: Path) -> None:
    result = _verify(tmp_path, _capsule(tmp_path))
    assert (result.passed, result.evidence_checked) == (True, True), result.message
    assert result.message == "SoD verification passed"


def test_a_file_the_capsule_does_not_name_may_be_added(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    policy, bundles = _approved(tmp_path, capsule)
    (capsule / "report.html").write_text("derived\n")
    assert verify_sod(RUN, policy, bundles, capsule_dir=capsule).passed


def test_changed_removed_and_added_evidence_fails_and_is_named(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    policy, bundles = _approved(tmp_path, capsule)
    (capsule / "outputs" / "stdout.txt").write_text("forged\n")
    (capsule / "trace.jsonl").unlink()
    (capsule / "tool-calls.jsonl").write_text('{"tool": "forged"}\n')

    result = verify_sod(RUN, policy, bundles, capsule_dir=capsule)

    assert (result.passed, result.exit_code, result.approver_subject) == (False, 10, None)
    assert "changed or unreadable (1): outputs/stdout.txt" in result.message
    assert "missing (1): trace.jsonl" in result.message
    assert "added after the capsule was finalised (1): tool-calls.jsonl" in result.message


def test_a_capsule_reduced_to_its_manifest_never_passes(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    policy, bundles = _approved(tmp_path, capsule)
    (capsule / "outputs" / "stdout.txt").unlink()
    (capsule / "trace.jsonl").unlink()

    result = verify_sod(RUN, policy, bundles, capsule_dir=capsule)

    assert (result.passed, result.exit_code) == (False, 10)
    assert "missing (2)" in result.message


def test_a_link_in_place_of_an_evidence_file_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    policy, bundles = _approved(tmp_path, capsule)
    copy = tmp_path / "same-bytes"
    copy.write_bytes((capsule / "trace.jsonl").read_bytes())
    (capsule / "trace.jsonl").unlink()
    (capsule / "trace.jsonl").symlink_to(copy)

    result = verify_sod(RUN, policy, bundles, capsule_dir=capsule)

    assert (result.passed, result.exit_code) == (False, 10)
    assert "trace.jsonl" in result.message


@pytest.mark.parametrize("listed", [["trace.jsonl"], "trace.jsonl", {1: {}}])
def test_a_digest_map_that_is_no_file_list_fails(tmp_path: Path, listed: object) -> None:
    result = _verify(tmp_path, _capsule(tmp_path, evidence_digests=listed))
    assert (result.passed, result.exit_code) == (False, 10)


def test_a_signed_manifest_with_a_repeated_key_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    manifest = capsule / "capsule.yaml"
    manifest.write_text("status: forged\n" + manifest.read_text() + "status: success\n")

    result = _verify(tmp_path, capsule)

    assert (result.passed, result.exit_code) == (False, 10)
    assert "repeated key" in result.message


@pytest.mark.parametrize("digests", [None, {}])
def test_a_manifest_that_lists_no_files_says_not_checked(
    tmp_path: Path, digests: dict[str, Any] | None
) -> None:
    capsule = _capsule(tmp_path, evidence_digests=digests)
    (capsule / "trace.jsonl").unlink()  # no file that a *_ref field names is there
    result = _verify(tmp_path, capsule)
    assert (result.passed, result.evidence_checked) == (True, False), result.message
    assert "evidence files not checked" in result.message
    assert result.evidence_not_checked


def test_an_empty_digest_map_beside_a_referenced_file_fails(tmp_path: Path) -> None:
    result = _verify(tmp_path, _capsule(tmp_path, evidence_digests={}))
    assert (result.passed, result.exit_code) == (False, 10)
    assert "added after the capsule was finalised (1): trace.jsonl" in result.message


def test_without_a_capsule_the_files_are_not_checked(tmp_path: Path) -> None:
    policy, bundles = _approved(tmp_path, _capsule(tmp_path))
    result = verify_sod(RUN, policy, bundles)
    assert (result.passed, result.evidence_checked) == (True, False)
    assert "evidence files not checked: no capsule directory" in result.message


def test_a_bypass_does_not_pass_changed_evidence(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    policy, bundles = _stores(tmp_path)
    until = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    predicate = build_bypass_predicate(
        RUN, capsule_content_digest(capsule), "production", "x" * 60, "approver", until, []
    )
    bundles.put_bypass(RUN, sign_promote_envelope(
        json.dumps(predicate).encode(), BYPASS_PAYLOAD_TYPE,
        KEYS / "approver.pem", KEYS / "approver_cert.pem",
    ), until)
    whole = verify_sod(RUN, policy, bundles, capsule_dir=capsule, require_bypass_audit=False)
    assert (whole.passed, whole.bypass_used, whole.evidence_checked) == (True, True, True)

    (capsule / "trace.jsonl").write_text("forged\n")
    result = verify_sod(RUN, policy, bundles, capsule_dir=capsule, require_bypass_audit=False)

    assert (result.passed, result.exit_code, result.bypass_used) == (False, 10, False)


@pytest.mark.parametrize(
    ("extra", "says"),
    [
        ({}, "evidence files: match the signed capsule.yaml"),
        ({"evidence_digests": None}, "evidence files: not checked"),
    ],
)
def test_the_command_says_whether_the_files_were_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any], says: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")
    capsule = _capsule(tmp_path, **extra)
    _approved(tmp_path, capsule)
    done = CliRunner().invoke(app, [
        "seal", "verify", str(capsule), "--db", str(tmp_path / "merkle.db"),
        "--data-dir", str(tmp_path / "data"),
    ])
    assert done.exit_code == 0, done.output
    assert says in " ".join(done.output.split())


def test_propose_refuses_files_that_are_not_as_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    capsule = _capsule(tmp_path)
    _stores(tmp_path)  # a policy, without which nothing is proposed anyway
    (capsule / "trace.jsonl").write_text("forged\n")

    done = CliRunner().invoke(app, [
        "seal", "propose", str(capsule),
        "--justification", "Ready for production after the full review.",
        "--db", str(tmp_path / "merkle.db"), "--data-dir", str(tmp_path / "data"),
        "--key", str(KEYS / "proposer.pem"), "--cert", str(KEYS / "proposer_cert.pem"),
    ])

    assert done.exit_code == 1, done.output
    said = " ".join(done.output.split())
    assert "trace.jsonl" in said and "nothing was proposed" in said
