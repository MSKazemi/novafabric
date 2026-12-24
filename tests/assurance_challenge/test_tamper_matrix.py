"""Six alterations, one per case, against each of the product's own verifiers.

A case passes only when the verifier exits 1 **and** its report says it did not
pass. The intact artifacts are accepted by the same commands, so a verifier that
refused everything would fail here too. A case the product does not yet meet stays,
marked ``xfail(strict=True)`` with its reason.

These are self-run regression cases, not an independent audit:
``docs/verifier-challenge-cases.md``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from assurance_challenge import cases, corpus
from novafabric.cli.main import app

Members = dict[str, bytes]

ALTERATIONS = (
    "changed_byte",
    "removed_file",
    "added_file",
    "swapped_signature",
    "truncated_manifest",
    "reordered_log_entry",
)


def _flip_one_byte(data: bytes) -> bytes:
    return data[:2] + bytes([data[2] ^ 1]) + data[3:]


def _swap_first_two_lines(data: bytes) -> bytes:
    first, second, *rest = data.splitlines(keepends=True)
    return b"".join([second, first, *rest])


def _rewrite(path: Path, change: Callable[[bytes], bytes]) -> None:
    path.write_bytes(change(path.read_bytes()))


# ----------------------------------------------------------------- capsule


def _build_capsule(kit: cases.Kit, case: Path) -> Path:
    return cases.build(kit, "P01", ["integrity"], case) / "capsule"


def _alter_capsule(kit: cases.Kit, name: str, capsule: Path, work: Path) -> None:
    if name == "changed_byte":
        _rewrite(capsule / "trace.jsonl", _flip_one_byte)
    elif name == "removed_file":
        (capsule / "tool-calls.jsonl").unlink()
    elif name == "added_file":
        (capsule / "added-later.txt").write_text("not named by the seal\n")
    elif name == "swapped_signature":
        # A genuine signature by the same key, taken from a different capsule.
        donor = work / "donor"
        written = corpus.write(donor, corpus.files(tool_calls=2), corpus.manifest(tool_calls=2))
        kit.seal(donor, written)
        other = json.loads((donor / ".seal" / "manifest.dsse").read_text())
        path = capsule / ".seal" / "manifest.dsse"
        envelope = json.loads(path.read_text())
        envelope["signatures"][0]["sig"] = other["signatures"][0]["sig"]
        path.write_text(json.dumps(envelope))
    elif name == "truncated_manifest":
        _rewrite(capsule / "capsule.yaml", lambda data: data[: len(data) // 2])
    elif name == "reordered_log_entry":
        _rewrite(capsule / "tool-calls.jsonl", _swap_first_two_lines)
    else:
        raise KeyError(name)


#: What ``nova verify`` must give as its reason, so no case passes on an unrelated error.
CAPSULE_REASON = {
    "changed_byte": "modified after sealing: trace.jsonl",
    "removed_file": "evidence file missing: tool-calls.jsonl",
    "added_file": "added-later.txt",
    "swapped_signature": "signature mismatch",
    "truncated_manifest": "capsule.yaml disagrees with the signed payload",
    "reordered_log_entry": "modified after sealing: tool-calls.jsonl",
}


def _verify(kit: cases.Kit, capsule: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    anchor = kit.signer / "keys" / "novaseal" / "ca.crt.pem"
    done = CliRunner().invoke(
        app, ["verify", "--json", "--ca-bundle", str(anchor), *extra, str(capsule)]
    )
    return done.exit_code, json.loads(done.stdout)


def _assure(capsule: Path) -> tuple[int, dict[str, Any]]:
    done = CliRunner().invoke(app, ["assure", str(capsule), "--format", "json"])
    return done.exit_code, json.loads(done.stdout)


def _known_gap(name: str, reason: str) -> Any:
    mark = pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)
    return pytest.param(name, marks=mark, id=name)


@pytest.mark.parametrize(
    "name",
    [
        _known_gap(n, "by default nova verify lists a file added after sealing and exits 0; "
                   "only --strict refuses it")
        if n == "added_file"
        else n
        for n in ALTERATIONS
    ],
)
def test_nova_verify_refuses_an_altered_capsule(
    name: str, kit: cases.Kit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _build_capsule(kit, tmp_path / "case")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(kit.signer))
    _alter_capsule(kit, name, capsule, tmp_path)
    code, report = _verify(kit, capsule)
    assert CAPSULE_REASON[name] in json.dumps(report), report
    assert (code, report["valid"]) == (1, False), report


@pytest.mark.parametrize(
    "name",
    [
        _known_gap(n, "by default nova assure exits 0 on a file added after sealing; "
                   "only --strict refuses it")
        if n == "added_file"
        else n
        for n in ALTERATIONS
    ],
)
def test_nova_assure_refuses_an_altered_capsule(
    name: str, kit: cases.Kit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _build_capsule(kit, tmp_path / "case")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(kit.signer))
    _alter_capsule(kit, name, capsule, tmp_path)
    code, report = _assure(capsule)
    assert code == 1 and report["integrity"] != "digests_match", report["integrity_detail"]


def test_strict_modes_refuse_the_added_file_and_accept_the_intact_capsule(
    kit: cases.Kit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _build_capsule(kit, tmp_path / "case")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(kit.signer))
    # nova verify takes the anchor as an option, nova assure from the signing profile.
    profile = yaml.safe_load((kit.signer / "novaseal.yaml").read_text())
    profile["ca_bundle"] = str(kit.signer / "keys" / "novaseal" / "ca.crt.pem")
    (tmp_path / "pinned.yaml").write_text(yaml.safe_dump(profile))
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(tmp_path / "pinned.yaml"))
    for added, code in ((False, 0), (True, 1)):
        if added:
            _alter_capsule(kit, "added_file", capsule, tmp_path)
        assert _verify(kit, capsule, "--strict")[0] == code
        assure = CliRunner().invoke(app, ["assure", str(capsule), "--strict"])
        assert assure.exit_code == code, assure.output


def test_the_intact_capsule_is_accepted(
    kit: cases.Kit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _build_capsule(kit, tmp_path / "case")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(kit.signer))
    code, report = _verify(kit, capsule)
    assert (code, report["valid"]) == (0, True), report
    code, report = _assure(capsule)
    assert (code, report["integrity"]) == (0, "digests_match"), report


# --------------------------------------------------------- Evidence Bundle


def _alter_bundle(name: str, data: Members) -> None:
    """Apply one alteration, recomputing the unsigned digests an editor could recompute."""
    if name == "changed_byte":
        path = "run-capsule/trace.jsonl"
        data[path] = _flip_one_byte(data[path])
    elif name == "removed_file":
        del data["run-capsule/env.lock"]
    elif name == "added_file":
        data["run-capsule/added-later.txt"] = b"not named by any signature\n"
    elif name == "swapped_signature":
        # Both are genuine signatures by the bundle signer, over different statements.
        run, redaction = "signatures/run.sig", "signatures/redaction.sig"
        data[run], data[redaction] = data[redaction], data[run]
        cases._restate(data, run)
        cases._restate(data, redaction)
    elif name == "truncated_manifest":
        data["manifest.json"] = data["manifest.json"][: len(data["manifest.json"]) // 2]
    elif name == "reordered_log_entry":
        path = "run-capsule/tool-calls.jsonl"
        data[path] = _swap_first_two_lines(data[path])
        cases._restate(data, path)
    else:
        raise KeyError(name)


BUNDLE_REASON = {
    "changed_byte": "run-capsule/trace.jsonl differs",
    "removed_file": "run-capsule/env.lock is listed",
    "added_file": "run-capsule/added-later.txt is not covered",
    "swapped_signature": "detached signature differs",
    "truncated_manifest": "manifest.json is not valid JSON",
    "reordered_log_entry": "run-capsule/tool-calls.jsonl differs",
}


def _verify_bundle(kit: cases.Kit, bundle: Path) -> tuple[int, dict[str, Any]]:
    public = kit.key("bundle-signer").with_suffix(".pub")
    done = CliRunner().invoke(app, ["verify", "--json", "--public-key", str(public), str(bundle)])
    return done.exit_code, json.loads(done.stdout)


@pytest.mark.parametrize("name", ALTERATIONS)
def test_nova_verify_refuses_an_altered_bundle(
    name: str, kit: cases.Kit, intact_bundle: Path, tmp_path: Path
) -> None:
    data = cases._read(intact_bundle)
    _alter_bundle(name, data)
    bundle = tmp_path / "bundle.zip"
    cases._write(bundle, data)
    code, report = _verify_bundle(kit, bundle)
    assert (code, report["valid"]) == (1, False), report
    assert BUNDLE_REASON[name] in json.dumps(report), report


def test_the_intact_bundle_is_accepted(
    kit: cases.Kit, intact_bundle: Path, tmp_path: Path
) -> None:
    # Rewritten by the same zip writer as the altered ones, so the writer is not the cause.
    bundle = tmp_path / "bundle.zip"
    cases._write(bundle, cases._read(intact_bundle))
    code, report = _verify_bundle(kit, bundle)
    assert (code, report["valid"], report["signer_pinned"]) == (0, True, True), report
