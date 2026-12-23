"""``nova incident handover`` — a signed link between an incident and its evidence."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair

runner = CliRunner()

_TITLE = "free text an operator typed"


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_INCIDENTS_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)


def _key(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "keys").mkdir()
    return generate_keypair(tmp_path / "keys")


def _bundle(tmp_path: Path, key: Path, name: str = "evidence.zip") -> tuple[Path, str]:
    """A signed Evidence Bundle of one captured run, and that run's id."""
    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    out = tmp_path / name
    result = runner.invoke(
        app, ["export-evidence", str(run.capsule_dir), "--key", str(key), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        envelope = json.loads(zf.read("attestations/run.intoto.json"))
    statement = json.loads(base64.b64decode(envelope["payload"]))
    return out, statement["predicate"]["run_id"]


def _open_incident(*run_ids: str) -> str:
    args = [
        "incident", "open", "--title", _TITLE, "--classification", "unauthorized_tool_use",
        "--severity", "high", "--occurred-at", "2026-06-10T08:00:00+00:00",
    ]  # fmt: skip
    for run_id in run_ids:
        args += ["--run-id", run_id]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    return result.output.split()[2]


def _handover(incident_id: str, key: Path, out: Path, *bundles: Path) -> Result:
    args = ["incident", "handover", incident_id, "--key", str(key), "--output", str(out)]
    for bundle in bundles:
        args += ["--bundle", str(bundle)]
    return runner.invoke(app, args)


def _statement(path: Path) -> dict[str, Any]:
    return json.loads(base64.b64decode(json.loads(path.read_text())["payload"]))


def test_handover_binds_the_incident_to_its_bundle_and_verifies(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id, "run-nobody-exported")
    out = tmp_path / "handover.json"

    result = _handover(incident_id, key, out, bundle)

    assert result.exit_code == 0, result.output
    assert "run-nobody-exported" in result.output
    statement = _statement(out)
    assert statement["subject"] == [
        {"name": bundle.name, "digest": {"sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()}}
    ]
    predicate = statement["predicate"]
    assert predicate["incident"]["id"] == incident_id
    assert predicate["incident"]["source"] == "operator_asserted"
    assert predicate["bundles"][0]["run_ids"] == [run_id]
    assert predicate["runs_without_evidence"] == ["run-nobody-exported"]
    assert predicate["cause"] == "not_stated"
    assert predicate["does_not_prove"]
    assert _TITLE not in json.dumps(statement)

    verified = runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)])
    assert verified.exit_code == 0, verified.output


def test_an_edited_handover_fails_verification(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    out = tmp_path / "handover.json"
    assert _handover(_open_incident(run_id), key, out, bundle).exit_code == 0

    envelope = json.loads(out.read_text())
    statement = _statement(out)
    statement["predicate"]["incident"]["severity"] = "low"
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    out.write_text(json.dumps(envelope))

    assert runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)]).exit_code == 1


def test_a_modified_bundle_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    with zipfile.ZipFile(bundle, "a") as zf:
        zf.writestr("run-capsule/added-later.txt", "x")
    out = tmp_path / "handover.json"

    result = _handover(_open_incident(run_id), key, out, bundle)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_a_file_that_is_not_a_bundle_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    not_zip = tmp_path / "notes.zip"
    not_zip.write_text("not a zip")
    out = tmp_path / "handover.json"

    result = _handover(_open_incident("run-a"), key, out, not_zip)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_a_bundle_of_an_unlinked_run_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, _run_id = _bundle(tmp_path, key)
    out = tmp_path / "handover.json"

    result = _handover(_open_incident("some-other-run"), key, out, bundle)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_the_output_never_overwrites_a_bundle(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    before = bundle.read_bytes()

    result = _handover(_open_incident(run_id), key, bundle, bundle)

    assert result.exit_code == 1, result.output
    assert bundle.read_bytes() == before


def test_an_unknown_incident_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, _run_id = _bundle(tmp_path, key)

    result = _handover("inc-missing", key, tmp_path / "handover.json", bundle)

    assert result.exit_code == 1
    assert "not found" in result.output


def test_the_handover_says_who_signed_each_bundle_and_applies_the_trust_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    trust = tmp_path / "trusted.pem"
    monkeypatch.delenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", raising=False)

    # No trust list: still written, and it says the signer was not checked.
    result = _handover(incident_id, key, out, bundle)
    assert result.exit_code == 0, result.output
    predicate = _statement(out)["predicate"]
    (entry,) = predicate["bundles"]
    assert entry["signer_trust"] == "unanchored"
    assert entry["signer_fingerprints"][0].startswith("sha256:")
    assert entry["seal_notes"] == []
    assert predicate["runs_with_unanchored_evidence"] == [run_id]
    assert any("unanchored" in line for line in predicate["does_not_prove"])
    assert "Warning" in result.output and run_id in result.output

    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(trust))
    trust.write_bytes(pub.read_bytes())
    result = _handover(incident_id, key, out, bundle)
    assert result.exit_code == 0, result.output
    predicate = _statement(out)["predicate"]
    assert predicate["bundles"][0]["signer_trust"] == "anchored"
    assert predicate["runs_with_unanchored_evidence"] == []
    assert "Warning" not in result.output

    # A trust list that does not hold the signer, or cannot be used, refuses.
    other = generate_keypair(tmp_path / "other")[1].read_bytes()
    for content in (other, b"not a key"):
        trust.write_bytes(content)
        refused = tmp_path / "refused.json"
        result = _handover(incident_id, key, refused, bundle)
        assert result.exit_code == 1, result.output
        assert not refused.exists()


def _linked_handover(incident_id: str, key: Path, out: Path, bundle: Path, *links: str) -> Result:
    args = ["incident", "handover", incident_id, "--key", str(key), "--output", str(out)]
    args += ["--bundle", str(bundle)]
    for link in links:
        args += ["--link", link]
    return runner.invoke(app, args)


def test_links_are_signed_as_claims_and_verification_says_so(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    refs = {
        "decision": "ADR-12",
        "approval": "CHG-4411",
        "investigation": "https://tracker.example/INC-7#note-2",
        "pull_request": "https://git.example/org/repo/pull/9",
        "retest": "run-after-fix",
    }

    # Without --link the statement is what it was before the field existed.
    assert _handover(incident_id, key, out, bundle).exit_code == 0
    assert "links" not in _statement(out)["predicate"]

    result = _linked_handover(
        incident_id, key, out, bundle, *(f"{kind}={ref}" for kind, ref in refs.items())
    )

    assert result.exit_code == 0, result.output
    assert _statement(out)["predicate"]["links"] == [
        {"kind": kind, "ref": ref, "source": "operator_asserted"} for kind, ref in refs.items()
    ]
    verified = runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)])
    assert verified.exit_code == 0, verified.output
    for ref in refs.values():
        assert ref in verified.output
    assert "claims" in verified.output and "not checked" in verified.output

    envelope = json.loads(out.read_text())
    statement = _statement(out)
    statement["predicate"]["links"][1]["ref"] = "CHG-0000"
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    out.write_text(json.dumps(envelope))
    assert runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)]).exit_code == 1


def test_a_link_that_is_malformed_or_holds_a_secret_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    secret = "AKIA" + "Q7ZLM2XW3RTB4KDN"
    for link in (
        "ADR-12",  # no kind
        "cause=ADR-12",  # unknown kind
        "decision=",
        "decision=two words",
        "decision=" + "x" * 2049,
        "pull_request=https://user:pw@git.example/pull/9",
        "pull_request=https://git.example/pull/9?t=abc",
        f"approval={secret}",
    ):
        result = _linked_handover(incident_id, key, out, bundle, link)

        assert result.exit_code == 1, (link[:40], result.output)
        assert not out.exists(), link[:40]
        assert secret not in result.output and "user:pw" not in result.output
