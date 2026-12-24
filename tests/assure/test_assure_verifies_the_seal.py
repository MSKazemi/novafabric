"""``nova assure`` verifies the seal it reads, and neither command claims completeness.

A digest comparison says the files are the ones an envelope names, not that the
envelope is genuine, and no artifact can show an event that was never written.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
from pathlib import Path
from typing import Any

import pytest
from assurance_challenge import corpus
from seal._x509_pki import NOW, Node, Pki, make_cert, make_pki
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    result = CliRunner().invoke(app, ["seal", "init", "--home", str(root)])
    assert result.exit_code == 0, result.output
    return root


@pytest.fixture
def sealed(tmp_path: Path, home: Path) -> Path:
    cap = tmp_path / "cap"
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest()))
    return cap


def _plain(tmp_path: Path, content: dict[str, str] | None = None, **fields: Any) -> Path:
    cap = tmp_path / "plain"
    corpus.write(cap, content or corpus.files(), corpus.manifest(**fields))
    return cap


def _assure(cap: Path, expected_exit: int) -> dict[str, Any]:
    result = CliRunner().invoke(app, ["assure", str(cap), "--format", "json"])
    assert result.exit_code == expected_exit, result.output
    data = json.loads(result.stdout)
    assert isinstance(data, dict)
    return data


def _break_signature(cap: Path) -> None:
    path = cap / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    signature = bytearray(base64.b64decode(envelope["signatures"][0]["sig"]))
    signature[-1] ^= 1
    envelope["signatures"][0]["sig"] = base64.b64encode(bytes(signature)).decode()
    path.write_text(json.dumps(envelope))


# ------------------------------------------------------------------ signature


def test_an_intact_seal_is_verified_but_its_signer_is_not_vouched_for(sealed: Path) -> None:
    data = _assure(sealed, 0)
    assert data["integrity"] == "digests_match"
    assert data["signer_trust"] == "self-asserted"


def test_a_signature_that_does_not_verify_fails(sealed: Path) -> None:
    _break_signature(sealed)
    data = _assure(sealed, 1)
    assert data["integrity"] == "seal_invalid"
    assert data["overall_status"] == "FAIL"
    assert data["integrity_detail"]
    assert data["signer_trust"] == "not_checked"
    assert data["fail_count"] == 0  # no category is blamed for it


def test_an_unsealed_capsule_has_no_signer(tmp_path: Path) -> None:
    data = _assure(_plain(tmp_path), 0)
    assert (data["integrity"], data["signer_trust"]) == ("unsealed", "not_checked")


def test_a_seal_config_that_cannot_be_read_is_not_a_pass(sealed: Path, home: Path) -> None:
    (home / "novaseal.yaml").write_text("key: [unclosed\n")
    data = _assure(sealed, 1)
    assert data["integrity"] == "unverifiable"


def test_a_special_file_planted_after_sealing_fails(sealed: Path) -> None:
    os.mkfifo(sealed / "pipe")
    assert _assure(sealed, 1)["integrity"] == "seal_invalid"


def test_evidence_added_after_sealing_is_not_passed_under_the_seal(
    tmp_path: Path, home: Path
) -> None:
    """The check would read bytes the seal never saw, so it is skipped, never passed."""
    content = corpus.files()
    proof = content.pop("redaction-proof.json")
    cap = tmp_path / "noproof"
    corpus.seal(cap, corpus.write(cap, content, corpus.manifest()))
    (cap / "redaction-proof.json").write_text(proof)
    data = _assure(cap, 0)
    assert data["integrity"] == "digests_match"
    status = {r["check_id"]: r["status"] for r in data["results"]}
    assert status["LLM02"] == "SKIP"
    assert "LLM02" in data["not_assessed"]


# ------------------------------------------------------------------- --strict


def _assure_strict(cap: Path, expected_exit: int, *extra: str) -> dict[str, Any]:
    result = CliRunner().invoke(app, ["assure", str(cap), "--strict", "--format", "json", *extra])
    assert result.exit_code == expected_exit, result.output
    data = json.loads(result.stdout)
    assert isinstance(data, dict)
    return data


def test_a_file_added_after_sealing_is_listed_and_does_not_fail_a_plain_run(sealed: Path) -> None:
    (sealed / "c2pa-manifest.json").write_text("{}")
    data = _assure(sealed, 0)
    assert data["not_covered_by_seal"] == ["c2pa-manifest.json"]
    assert data["strict"] is False


def test_strict_fails_on_a_file_added_after_sealing_and_names_it(sealed: Path) -> None:
    (sealed / "c2pa-manifest.json").write_text("{}")
    data = _assure_strict(sealed, 1)
    assert data["strict"] is True
    assert data["overall_status"] == "FAIL"
    assert data["not_covered_by_seal"] == ["c2pa-manifest.json"]
    assert data["integrity"] == "digests_match"  # the seal itself is fine


def test_strict_text_report_lists_the_file_as_not_covered_by_the_seal(sealed: Path) -> None:
    (sealed / "c2pa-manifest.json").write_text("{}")
    result = CliRunner().invoke(app, ["assure", str(sealed), "--strict"])
    out = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "not covered by the seal" in out.lower()
    assert "c2pa-manifest.json" in out


def test_strict_fails_on_evidence_added_after_sealing_that_a_check_would_read(
    tmp_path: Path, home: Path
) -> None:
    """Plain: the check is skipped and the run exits 0. Strict: the same capsule exits 1."""
    content = corpus.files()
    proof = content.pop("redaction-proof.json")
    cap = tmp_path / "noproof"
    corpus.seal(cap, corpus.write(cap, content, corpus.manifest()))
    (cap / "redaction-proof.json").write_text(proof)
    assert _assure(cap, 0)["not_covered_by_seal"] == ["redaction-proof.json"]
    data = _assure_strict(cap, 1)
    assert data["not_covered_by_seal"] == ["redaction-proof.json"]
    assert {r["check_id"]: r["status"] for r in data["results"]}["LLM02"] == "SKIP"


def _codes(data: dict[str, Any]) -> list[str]:
    assert all(r["reason"] for r in data["strict_refusals"])
    return [r["code"] for r in data["strict_refusals"]]


@pytest.fixture
def anchored(home: Path) -> None:
    """The reviewer names the CA that issued the local signer in ``novaseal.yaml``."""
    config = home / "novaseal.yaml"
    config.write_text(
        config.read_text() + f"\nca_bundle: {home / 'keys' / 'novaseal' / 'ca.crt.pem'}\n"
    )


def _sealed_with(tmp_path: Path, **fields: Any) -> Path:
    cap = tmp_path / "cap"
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest(**fields)))
    return cap


def _jailbreak(disposition: str, verdict: str) -> dict[str, Any]:
    attempt = {
        "attempt_id": "a1",
        "payload_digest": "sha256:" + "0" * 64,
        "disposition": disposition,
        "verdict": verdict,
        "detected_at": "2026-01-01T00:00:00Z",
    }
    return {"safety": {"jailbreak": [attempt]}}


@pytest.mark.usefixtures("anchored")
def test_strict_passes_a_capsule_sealed_by_a_signer_the_reviewer_anchored(sealed: Path) -> None:
    data = _assure_strict(sealed, 0)
    assert data["signer_trust"] == "local-ca-pinned"
    assert _codes(data) == [] and data["not_covered_by_seal"] == []
    assert data["overall_status"] == "PASS"


def test_strict_refuses_a_signer_no_anchor_vouches_for(sealed: Path) -> None:
    assert _assure(sealed, 0)["strict_refusals"] == []  # a plain run still accepts it
    data = _assure_strict(sealed, 1)
    assert _codes(data) == ["identity-self-asserted"]
    assert data["integrity"] == "digests_match" and data["overall_status"] == "FAIL"


def test_strict_refuses_a_capsule_that_has_no_seal(tmp_path: Path) -> None:
    cap = _plain(tmp_path)
    assert _assure(cap, 0)["overall_status"] == "PASS"
    data = _assure_strict(cap, 1)
    assert _codes(data) == ["unsealed"]
    assert data["integrity"] == "unsealed" and data["not_covered_by_seal"] == []


@pytest.mark.usefixtures("anchored")
def test_strict_refuses_a_suspected_jailbreak_recorded_as_allowed(tmp_path: Path) -> None:
    cap = _sealed_with(tmp_path, facets=_jailbreak("allow", "suspected"))
    assert _assure(cap, 0)["overall_status"] == "WARN"
    data = _assure_strict(cap, 1)
    assert _codes(data) == ["allowed-attempt-unresolved"]
    assert {r["check_id"]: r["status"] for r in data["results"]}["LLM01"] == "WARN"


@pytest.mark.usefixtures("anchored")
@pytest.mark.parametrize(("disposition", "verdict"), [("block", "confirmed"), ("allow", "benign")])
def test_strict_passes_a_blocked_or_benign_attempt(
    tmp_path: Path, disposition: str, verdict: str
) -> None:
    cap = _sealed_with(tmp_path, facets=_jailbreak(disposition, verdict))
    assert _codes(_assure_strict(cap, 0)) == []


@pytest.mark.usefixtures("anchored")
def test_strict_does_not_refuse_a_threshold_warning(tmp_path: Path) -> None:
    """A long honest run warns (LLM10); it is not evidence of an attack."""
    data = _assure_strict(_sealed_with(tmp_path, duration_ms=2_000_000), 0)
    assert data["overall_status"] == "WARN" and _codes(data) == []


def test_strict_gives_no_extra_reason_for_a_seal_that_already_fails(sealed: Path) -> None:
    _break_signature(sealed)
    data = _assure_strict(sealed, 1)
    assert data["integrity"] == "seal_invalid" and _codes(data) == []


def test_the_strict_text_report_gives_every_reason(sealed: Path) -> None:
    (sealed / "added.txt").write_text("x")
    result = CliRunner().invoke(app, ["assure", str(sealed), "--strict"])
    assert result.exit_code == 1, result.output
    assert "identity-self-asserted: no trust anchor vouches for who signed" in result.output
    assert "files-not-covered: the capsule holds files its seal does not cover" in result.output


# --------------------------------------------------------------- completeness


def test_completeness_is_never_reported_as_complete(sealed: Path) -> None:
    data = _assure(sealed, 0)
    assert (data["completeness"], data["completeness_detail"]) == ("unknown", [])


@pytest.mark.parametrize(
    "name", ["model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"]
)
def test_an_unreadable_record_makes_the_evidence_incomplete(tmp_path: Path, name: str) -> None:
    content = corpus.files()
    content[name] += '{"torn\n'
    data = _assure(_plain(tmp_path, content), 1)
    assert data["completeness"] == "incomplete"
    assert data["overall_status"] == "FAIL"
    assert name in " ".join(data["completeness_detail"])


def test_blank_lines_are_not_unreadable_records(tmp_path: Path) -> None:
    content = corpus.files()
    content["trace.jsonl"] += "\n   \n"
    assert _assure(_plain(tmp_path, content), 0)["completeness"] == "unknown"


def test_a_linked_record_stream_is_not_complete(tmp_path: Path) -> None:
    cap = _plain(tmp_path)
    (cap / "assets.jsonl").unlink()
    os.symlink(cap / "trace.jsonl", cap / "assets.jsonl")
    data = _assure(cap, 1)
    assert data["completeness"] == "incomplete"
    assert "assets.jsonl" in " ".join(data["completeness_detail"])


def test_fewer_tool_records_than_the_manifest_counts_is_incomplete(tmp_path: Path) -> None:
    data = _assure(_plain(tmp_path, corpus.files(tool_calls=2)), 1)
    assert data["completeness"] == "incomplete"


def test_a_capture_that_stopped_part_way_is_incomplete(tmp_path: Path) -> None:
    cap = _plain(tmp_path, metadata={"capture_incomplete": True})
    data = _assure(cap, 1)
    assert data["completeness"] == "incomplete"


def test_a_sound_seal_over_a_stopped_capture_is_incomplete_not_a_bad_seal(
    tmp_path: Path, home: Path
) -> None:
    cap = tmp_path / "cap"
    manifest = corpus.manifest(metadata={"capture_incomplete": True})
    corpus.seal(cap, corpus.write(cap, corpus.files(), manifest))
    data = _assure(cap, 1)
    assert data["integrity"] == "digests_match"
    assert data["completeness"] == "incomplete"
    assert data["overall_status"] == "FAIL"


@pytest.mark.parametrize("torn", [False, True], ids=["intact", "torn"])
def test_the_text_report_states_completeness_and_signer(
    tmp_path: Path, home: Path, torn: bool
) -> None:
    content = corpus.files()
    if torn:
        content["trace.jsonl"] += "{torn\n"
    cap = tmp_path / "cap"
    corpus.seal(cap, corpus.write(cap, content, corpus.manifest()))
    result = CliRunner().invoke(app, ["assure", str(cap)])
    assert result.exit_code == int(torn), result.output
    lines = result.output.splitlines()
    completeness = next(x for x in lines if x.startswith("Completeness:"))
    assert ("FAIL" in completeness) is torn
    assert "self-asserted" in next(x for x in lines if x.startswith("Signer:"))


# ---------------------------------------------------------------- nova verify


def test_verify_says_completeness_was_not_checked(sealed: Path) -> None:
    text = CliRunner().invoke(app, ["verify", str(sealed)])
    assert text.exit_code == 0, text.output
    assert "Completeness: UNKNOWN" in text.output
    data = json.loads(CliRunner().invoke(app, ["verify", "--json", str(sealed)]).stdout)
    assert (data["valid"], data["completeness"]) == (True, "not_checked")


def test_verify_json_never_claims_completeness_for_an_unsealed_capsule(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["verify", "--json", str(_plain(tmp_path))])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["completeness"] == "not_checked"


# ------------------------------------------------------------------ pinned CA


def _signing_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signer: Node, *, trusted: Pki
) -> None:
    """``novaseal.yaml`` that signs with *signer* and pins *trusted*'s CA chain."""
    work = tmp_path / "pki"
    work.mkdir(exist_ok=True)
    (work / "seal.key").write_bytes(signer.key_pem)
    (work / "seal.crt").write_bytes(signer.cert_pem)
    (work / "ca.pem").write_bytes(trusted.intermediate.cert_pem + trusted.root.cert_pem)
    config = work / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {work / 'seal.key'}\ncert_path: {work / 'seal.crt'}\n"
        f"tsa_url:\nmerkle_db: {work / 'merkle.db'}\nca_bundle: {work / 'ca.pem'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))


def _sealed_under_config(tmp_path: Path) -> Path:
    cap = tmp_path / "cap"
    corpus.seal(cap, corpus.write(cap, corpus.files(), corpus.manifest()))
    return cap


def test_a_signer_the_pinned_ca_issued_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pki = make_pki("pinned")
    _signing_config(tmp_path, monkeypatch, pki.leaf, trusted=pki)
    data = _assure(_sealed_under_config(tmp_path), 0)
    assert data["signer_trust"] == "ca-anchored"


def test_a_key_the_pinned_ca_did_not_issue_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pki = make_pki("pinned")
    _signing_config(tmp_path, monkeypatch, make_pki("other").leaf, trusted=pki)
    data = _assure(_sealed_under_config(tmp_path), 1)
    assert data["integrity"] == "seal_invalid"


def test_an_expired_signer_certificate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pki = make_pki("pinned")
    expired = make_cert(
        "expired-signer",
        issuer=pki.intermediate,
        ca=False,
        not_before=NOW - datetime.timedelta(days=30),
        not_after=NOW - datetime.timedelta(days=1),
    )
    _signing_config(tmp_path, monkeypatch, expired, trusted=pki)
    data = _assure(_sealed_under_config(tmp_path), 1)
    assert data["integrity"] == "seal_invalid"
    assert "not valid at validation time" in " ".join(data["integrity_detail"])


def test_a_signing_config_that_cannot_be_used_is_unverifiable(
    sealed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("profile: [")
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    data = _assure(sealed, 1)
    assert data["integrity"] == "unverifiable"
    assert data["overall_status"] == "FAIL"
