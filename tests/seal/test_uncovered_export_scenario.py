"""Two files added after sealing, through every command that reads or ships the capsule.

A sealed capsule gets ``outputs/planted-after-seal.txt`` (holding a key-shaped
string) and ``planted-after-seal.txt``. No command may carry them as sealed
evidence, or report a result that reads as if it had covered them.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

from novafabric.cli.main import app

from ._x509_pki import make_pki
from .test_uncovered_evidence import (  # noqa: F401 — _isolated is an autouse fixture
    _bundle,
    _captured,
    _export_blob,
    _export_cli,
    _isolated,
    _key,
    _other,
    _seal,
    _served,
    _verify_batch,
    runner,
)

ADDED = ("outputs/planted-after-seal.txt", "planted-after-seal.txt")
REASON = "added after sealing; not exported"


def _planted(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    (capsule / ADDED[0]).write_text("key = " + "AKIA" + "IOSFODNN7EXAMPLE" + "\n")
    (capsule / ADDED[1]).write_text("added after sealing\n")
    return capsule


def _flat(text: str) -> str:
    """Rich boxes a refusal and wraps it: drop the borders before joining the lines."""
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_evidence_bundle_leaves_added_files_out_and_signs_the_list(tmp_path: Path) -> None:
    capsule = _planted(tmp_path)
    out, output = _export_cli(capsule, tmp_path)
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
    assert not [n for n in names if "planted" in n or n.startswith("not-covered")]
    assert "note:" in output and all(name in output for name in ADDED)
    _, statements = _bundle(out)
    predicate = statements["attestations/run.intoto.json"]["predicate"]
    assert predicate["not_covered_by_seal"] == [
        {"path": name, "sha256": _digest(capsule / name), "reason": REASON}
        for name in sorted(ADDED)
    ]

    verified = runner.invoke(app, ["verify", str(out)])
    assert verified.exit_code == 0, verified.output
    assert all(name in _flat(verified.output) for name in ADDED)


def test_a_set_bundle_leaves_added_files_out_too(tmp_path: Path) -> None:
    from novafabric.evidence.bundle import CapsuleSetBundleBuilder
    from novafabric.evidence.signing import LocalSigner

    planted, covered = _planted(tmp_path), _other(tmp_path, "covered")
    out = CapsuleSetBundleBuilder(
        [planted, covered], LocalSigner(_key(tmp_path)), tmp_path / "set.zip"
    ).build()
    with zipfile.ZipFile(out) as zf:
        assert not [n for n in zf.namelist() if "planted" in n]
    _, statements = _bundle(out)
    listed = statements[f"attestations/{planted.name}/run.intoto.json"]["predicate"]
    assert [item["path"] for item in listed["not_covered_by_seal"]] == sorted(ADDED)
    assert runner.invoke(app, ["verify", str(out)]).exit_code == 0


def test_a_blob_member_holds_no_added_file_and_names_them_itself(tmp_path: Path) -> None:
    from novafabric.export_blob.packing import NOT_COVERED_HEADER, member_statement

    manifest = _export_blob(_planted(tmp_path), tmp_path)
    digest = manifest.members[0].content_hash.removeprefix("sha256:")
    blob = next(p for p in (tmp_path / "blobs").rglob("*") if p.is_file() and digest in str(p))
    with tarfile.open(blob) as tf:
        assert not [n for n in tf.getnames() if "planted" in n]
    stated = json.loads(member_statement(blob.read_bytes())[NOT_COVERED_HEADER])
    assert [item["path"] for item in stated] == sorted(ADDED)


def test_the_recipient_of_a_blob_export_is_told_and_strict_fails(tmp_path: Path) -> None:
    _export_blob(_planted(tmp_path), tmp_path)
    output = _verify_batch(tmp_path)
    assert all(name in output for name in ADDED)
    assert output.index(ADDED[1]) < output.rindex("VALID")

    path = tmp_path / "blobs" / "export-manifest.json"
    argv = ["verify", str(path), "--public-key", str(tmp_path / "signing.pub"), "--strict"]
    strict = runner.invoke(app, argv)
    assert strict.exit_code == 1, strict.output


def test_strict_passes_on_a_blob_export_with_every_file_covered(tmp_path: Path) -> None:
    _export_blob(_other(tmp_path, "covered"), tmp_path)
    _verify_batch(tmp_path)
    path = tmp_path / "blobs" / "export-manifest.json"
    argv = ["verify", str(path), "--public-key", str(tmp_path / "signing.pub"), "--strict"]
    strict = runner.invoke(app, argv)
    assert strict.exit_code == 0, strict.output


def test_the_trust_radar_names_added_files_and_is_not_attested(tmp_path: Path) -> None:
    covered, planted = _other(tmp_path, "covered"), _planted(tmp_path)
    control = runner.invoke(app, ["trust-radar", "--capsule", str(covered), "--json"])
    assert json.loads(control.output)["verdict"] == "attested"

    result = runner.invoke(app, ["trust-radar", "--capsule", str(planted), "--json"])
    radar = json.loads(result.output)
    assert radar["verdict"] == "partial"
    assert radar["not_covered_by_seal"] == list(ADDED)
    human = runner.invoke(app, ["trust-radar", "--capsule", str(planted)])
    assert all(name in _flat(human.output) for name in ADDED)
    assert _served(planted, "GET", "trust-radar")["not_covered_by_seal"] == list(ADDED)


def test_scan_secrets_scans_added_files_and_says_they_are_outside(tmp_path: Path) -> None:
    planted = _planted(tmp_path)
    plain = runner.invoke(app, ["scan-secrets", str(planted)])
    assert plain.exit_code == 0, plain.output
    text = _flat(plain.output)
    assert "outside the seal" in text and all(name in text for name in ADDED)
    assert f"aws-access-key-id in {ADDED[0]}" in text

    gated = runner.invoke(app, ["scan-secrets", str(planted), "--fail-on", "info"])
    assert gated.exit_code == 2, gated.output

    served = _served(planted, "GET", "scan-secrets?fail_on=info")
    assert served["outside_seal_files"] == sorted(ADDED)
    assert served["triggered"] is True and served["findings_count"]["total"] == 1

    covered = _other(tmp_path, "covered")
    assert "outside the seal" not in runner.invoke(app, ["scan-secrets", str(covered)]).output
    assert _served(covered, "GET", "scan-secrets")["outside_seal_files"] == []


def test_scan_secrets_reports_an_edited_sealed_file_as_tampered(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    proof = capsule / "redaction-proof.json"
    proof.write_text(json.dumps(json.loads(proof.read_text()) | {"findings": []}, indent=1))

    result = runner.invoke(app, ["scan-secrets", str(capsule), "--fail-on", "critical"])

    assert result.exit_code == 1, result.output
    assert "tampered" in result.output and "redaction-proof.json" in result.output
    radar = json.loads(
        runner.invoke(app, ["trust-radar", "--capsule", str(capsule), "--json"]).output
    )
    axes = {axis["key"]: axis["state"] for axis in radar["axes"]}
    assert radar["verdict"] == "critical"
    assert (axes["secret_scan"], axes["redaction_coverage"]) == ("fail", "fail")


@pytest.mark.parametrize("command", ["export-evidence", "export-blob"])
def test_a_strict_export_refuses_a_seal_without_digests(command: str, tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=False)
    out = tmp_path / "out"
    argv = {
        "export-evidence": [command, str(capsule), "--key", str(_key(tmp_path)),
                            "-o", str(out / "b.zip")],
        "export-blob": [command, "--dest", str(out), "-c", str(capsule)],
    }[command]

    refused = runner.invoke(app, [*argv, "--strict"])
    assert refused.exit_code == 1, refused.output
    assert "predates per-file digests" in _flat(refused.output)
    assert "files-not-covered" in _flat(refused.output)
    assert not [p for p in out.rglob("*") if p.is_file()]

    accepted = runner.invoke(app, argv)
    assert accepted.exit_code == 0, accepted.output
    assert "predates per-file digests" in _flat(accepted.output)


def _strict_argv(command: str, capsule: Path, tmp_path: Path) -> list[str]:
    out = tmp_path / "out"
    if command == "export-evidence":
        return [command, str(capsule), "--key", str(_key(tmp_path)), "-o", str(out / "b.zip")]
    return [command, "--dest", str(out), "-c", str(capsule)]


@pytest.mark.parametrize("command", ["export-evidence", "export-blob"])
def test_a_strict_export_refuses_a_file_added_after_sealing(command: str, tmp_path: Path) -> None:
    capsule = _planted(tmp_path)
    argv = _strict_argv(command, capsule, tmp_path)

    refused = runner.invoke(app, [*argv, "--strict"], env={"COLUMNS": "400"})

    message = _flat(refused.output)
    assert refused.exit_code == 1, refused.output
    assert "files-not-covered" in message and all(name in message for name in ADDED), message
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_file()]
    accepted = runner.invoke(app, argv)
    assert accepted.exit_code == 0, accepted.output


@pytest.mark.parametrize("command", ["export-evidence", "export-blob"])
def test_a_strict_export_of_an_edited_capsule_keeps_the_tamper_refusal(
    command: str, tmp_path: Path
) -> None:
    capsule = _planted(tmp_path)
    with (capsule / "outputs" / "stdout.txt").open("a") as stream:
        stream.write("edited after sealing\n")

    refused = runner.invoke(app, [*_strict_argv(command, capsule, tmp_path), "--strict"])

    assert refused.exit_code == 2, refused.output
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_file()]


@pytest.mark.parametrize("command", ["export-evidence", "export-blob"])
def test_a_strict_export_of_a_never_sealed_capsule_still_exports(
    command: str, tmp_path: Path
) -> None:
    capsule = _planted(tmp_path)
    shutil.rmtree(capsule / ".seal")

    result = runner.invoke(app, [*_strict_argv(command, capsule, tmp_path), "--strict"])

    assert result.exit_code == 0, result.output


def test_a_pinned_signer_ca_applies_to_every_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)  # writes a profile pinning the signer's own CA
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "novaseal.yaml"))
    argv = ["export-aibom", str(capsule), "-o", str(tmp_path / "ok.json")]
    assert runner.invoke(app, argv).exit_code == 0
    (tmp_path / "ca.pem").write_bytes(make_pki("someone-else").root.cert_pem)

    result = runner.invoke(app, ["export-aibom", str(capsule), "-o", str(tmp_path / "a.json")])

    assert result.exit_code != 0, result.output
    assert not (tmp_path / "a.json").exists()


def test_an_unreadable_profile_refuses_a_sealed_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "missing.yaml"))

    result = runner.invoke(app, ["export-aibom", str(capsule), "-o", str(tmp_path / "a.json")])

    assert result.exit_code != 0, result.output
    assert not (tmp_path / "a.json").exists()


# -- the other exports leave added files out -------------------------------------


def test_an_ro_crate_lists_added_files_instead_of_packing_them(tmp_path: Path) -> None:
    out = tmp_path / "crate.zip"
    result = runner.invoke(app, ["export-rocrate", str(_planted(tmp_path)), "--output", str(out)])

    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        assert not [n for n in zf.namelist() if "planted" in n]
        graph = json.loads(zf.read("ro-crate-metadata.json"))["@graph"]
    root = next(e for e in graph if e["@id"] == "./")
    assert [f["path"] for f in root["novafabric:notCoveredBySeal"]] == sorted(ADDED)


def test_an_adverse_action_pack_reads_no_added_input(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    (capsule / "inputs").mkdir(exist_ok=True)
    (capsule / "inputs" / "planted-application.txt").write_text("added after sealing\n")
    out = tmp_path / "aa.json"

    result = runner.invoke(app, ["export-adverse-action", "--run-id", str(capsule), "--out", str(out)])

    assert result.exit_code == 0, result.output
    pack = json.loads(out.read_text())
    assert pack["not_covered_by_seal"] == ["inputs/planted-application.txt"]
    assert not [f for f in pack["sealed_inputs"] if "planted" in json.dumps(f)]
    assert pack["capsule_ref"] == str(capsule)


def test_a_bagit_package_omits_added_files_and_says_so(tmp_path: Path) -> None:
    capsule = _planted(tmp_path)
    argv = ["export-examiner", "bagit", capsule.name, "-o", str(tmp_path), "-d", str(capsule)]

    result = runner.invoke(app, argv)

    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(tmp_path / f"{capsule.name}-bag.zip") as zf:
        assert not [n for n in zf.namelist() if "planted" in n]
        info = zf.read(f"{capsule.name}/bag-info.txt").decode()
    assert all(f"Payload-Omitted: {name} (not covered by the seal" in info for name in ADDED)


def test_an_annex_iv_document_does_not_cite_a_proof_added_after_sealing(tmp_path: Path) -> None:
    from .test_uncovered_evidence import _capsule

    covered, added = _other(tmp_path, "covered"), _capsule(tmp_path, "unnamed")
    documents = {}
    for label, capsule in (("covered", covered), ("added", added)):
        out = tmp_path / label
        argv = ["export-annex-iv", str(capsule), "--output-dir", str(out), "--deployment-id", "d1"]
        assert runner.invoke(app, argv).exit_code == 0
        documents[label] = next(out.glob("*.jsonld")).read_text()
    assert "redaction-proof.json" in documents["covered"]
    assert "redaction-proof.json" not in documents["added"]


def test_a_session_bundle_leaves_added_files_out_and_lists_them(tmp_path: Path) -> None:
    from novafabric.session import (
        add_member,
        export_session_bundle,
        new_session,
        save_session,
        verify_session_bundle,
    )

    capsule = _planted(tmp_path)
    root = tmp_path / "sessions"
    session = new_session(kind="conversation")
    save_session(session, root=root)
    add_member(session, capsule, root=root)
    save_session(session, root=root)
    out = tmp_path / "session.zip"

    export_session_bundle(session.session_id, out, root=root, capsule_base=capsule.parent)

    with zipfile.ZipFile(out) as zf:
        assert not [n for n in zf.namelist() if "planted" in n]
        [member] = json.loads(zf.read("session-bundle.json"))["members"]
    assert [f["path"] for f in member["not_covered_by_seal"]] == sorted(ADDED)
    report = verify_session_bundle(out)
    assert report.ok, report


@pytest.mark.parametrize("edited", ["redaction-proof.json", "model-calls.jsonl"])
def test_the_radar_shows_no_clean_secret_axis_over_an_edited_sealed_file(
    tmp_path: Path, edited: str
) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path)
    target = capsule / edited
    target.write_text(target.read_text() + " \n")

    radar = json.loads(runner.invoke(app, ["trust-radar", "--capsule", str(capsule), "--json"]).output)

    axes = {a["key"]: a["state"] for a in radar["axes"]}
    assert radar["verdict"] == "critical"
    assert "ok" not in (axes["secret_scan"], axes["redaction_coverage"]), axes


def test_an_absent_novaseal_yaml_pins_nothing(tmp_path: Path) -> None:
    from _seal_capsule import seal_in_place

    from novafabric.compliance.export._seal_guard import seal_is_valid_or_refuse

    capsule = _captured(tmp_path)
    seal_in_place(capsule, tmp_path / "ephemeral")  # self-signed key, no profile anywhere

    assert seal_is_valid_or_refuse(capsule) is True
