"""Synthetic validation of model and dataset provenance as sealed evidence.

No network, no model, no dataset: a fake Hub with the call shape of ``HfApi`` and a few
dummy files. Only existing modules are used. Several tests pin a **limit** of today's code
rather than a guarantee; each says so, and a change that closes the limit should update it.
"""

from __future__ import annotations

import hashlib
import json
import re
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.dataset_provenance import (
    DatasetProvenanceFacet,
    check_contamination,
    is_flagged,
    write_facet,
)
from novafabric.interop.hf_hub import (
    CLAIMS,
    EXTENSION_KEY,
    HubReference,
    InvalidHubReferenceError,
    attach_hub_references,
    check_revision_drift,
    declare_reference,
    references_from_manifest,
    resolve_reference,
    verify_local_file,
)
from novafabric.provenance.model_provenance import (
    CheckpointHop,
    UnresolvedParentError,
    build_chain,
    build_facet,
    check_fingerprint,
    facet_from_capsule,
    pin_fingerprint,
    verify_chain,
)

SHA_A = "a" * 40
SHA_B = "b" * 40
FILES = {
    "model.safetensors": b"synthetic weights",
    "tokenizer.json": b'{"synthetic": "tokenizer"}',
    "config.json": b'{"synthetic": "config"}',
}
#: On the real Hub small files such as ``config.json`` are plain git blobs with no SHA-256.
LFS = ("model.safetensors", "tokenizer.json")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(char: str) -> str:
    return "sha256:" + char * 64


class FakeHub:
    def __init__(self, commit: str = SHA_A, files: dict[str, bytes] | None = None) -> None:
        self.commit = commit
        self.files = files if files is not None else FILES

    def model_info(self, repo_id: str, **kwargs: Any) -> Any:
        siblings = [
            SimpleNamespace(
                rfilename=name,
                lfs={"sha256": _sha(data), "size": len(data)} if name in LFS else None,
            )
            for name, data in self.files.items()
        ]
        return SimpleNamespace(id=repo_id, sha=self.commit, last_modified=None, siblings=siblings)


def _resolve(revision: str | None = SHA_A, hub: FakeHub | None = None) -> HubReference:
    ref = declare_reference("model", "synthetic/historic", revision=revision)
    return resolve_reference(ref, files=list(FILES), api=hub or FakeHub(), environ={})


def _write_files(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        (root / name).write_bytes(data)


# -- identity, revisions, drift ----------------------------------------------


def test_only_a_full_commit_is_pinned_and_a_moved_branch_is_drift() -> None:
    assert _resolve(SHA_A).pinned is True
    before = _resolve("main", FakeHub(SHA_A))
    after = _resolve("main", FakeHub(SHA_B))
    assert before.pinned is False
    assert check_revision_drift(before, after) == "moved"


def test_weights_and_tokenizer_are_verified_but_a_plain_git_config_is_not(tmp_path: Path) -> None:
    _write_files(tmp_path, FILES)
    ref = _resolve()
    assert ref.unresolved_files == ["config.json"]
    for name in LFS:
        ref = verify_local_file(ref, name, tmp_path / name)
    assert ref.evidence_strength == "local_bytes_verified"
    # A digest the caller supplies for the config is recorded, and stays only declared.
    ref = verify_local_file(
        ref, "config.json", tmp_path / "config.json", expected_sha256=_sha(FILES["config.json"])
    )
    assert {f.path: f.source for f in ref.files}["config.json"] == "declared"


def test_a_swapped_tokenizer_withdraws_the_verified_strength(tmp_path: Path) -> None:
    _write_files(tmp_path, {**FILES, "tokenizer.json": b"another tokenizer"})
    ref = verify_local_file(_resolve(), "model.safetensors", tmp_path / "model.safetensors")
    ref = verify_local_file(ref, "tokenizer.json", tmp_path / "tokenizer.json")
    assert (ref.evidence_strength, ref.reason) == ("hub_resolved", "local_digest_mismatch")


def test_an_offline_lookup_is_recorded_as_unknown_not_as_unchanged() -> None:
    online = _resolve("main")
    offline = resolve_reference(
        declare_reference("model", "synthetic/historic", revision="main"),
        environ={"HF_HUB_OFFLINE": "1"},
    )
    assert (offline.evidence_strength, offline.reason) == ("declared_only", "offline")
    assert check_revision_drift(online, offline) == "unknown"


# -- missing and contradictory provenance --------------------------------------


def test_a_capsule_without_provenance_reads_as_empty_and_is_unchanged() -> None:
    manifest = {"run_id": "x"}
    assert references_from_manifest(manifest) == []
    assert facet_from_capsule(manifest) is None
    assert attach_hub_references(manifest, []) is manifest


def test_a_missing_parent_checkpoint_is_reported() -> None:
    orphan = CheckpointHop(
        stage="sft", checkpoint_id="ft", checkpoint_digest=_digest("2"), parent=_digest("9")
    )
    flags = verify_chain([orphan])
    assert flags.no_broken_parent is False
    with pytest.raises(UnresolvedParentError):
        build_chain([orphan])


def test_a_fingerprint_is_unpinned_without_an_observation_and_a_swap_is_a_mismatch() -> None:
    facet = build_facet("synthetic/historic", weight_fingerprint=pin_fingerprint(_digest("1")))
    assert check_fingerprint(facet, None).status == "unpinned"
    assert check_fingerprint(facet, _digest("2")).status == "mismatch"


def test_limit_two_receipts_that_contradict_each_other_are_both_kept_silently() -> None:
    first = _resolve("main", FakeHub(SHA_A))
    second = _resolve("main", FakeHub(SHA_B))
    refs = references_from_manifest(attach_hub_references({}, [first, second]))
    assert {r.resolved_sha for r in refs} == {SHA_A, SHA_B}
    assert {r.evidence_strength for r in refs} == {"hub_resolved"}


def test_limit_a_hand_written_receipt_with_consistent_fields_is_accepted() -> None:
    """The validators check consistency, not origin: strength is the producer's own claim."""
    forged = _resolve().model_dump()
    forged["files"] = [
        {"path": "model.safetensors", "sha256": "0" * 64, "source": "hub_lfs",
         "local_verified": True}
    ]
    forged["evidence_strength"] = "local_bytes_verified"
    with pytest.raises(ValueError):
        HubReference.model_validate(forged)  # the claim text no longer matches
    forged["claim"] = CLAIMS["local_bytes_verified"]
    assert HubReference.model_validate(forged).evidence_strength == "local_bytes_verified"


def test_a_strength_without_a_resolution_is_refused() -> None:
    forged = declare_reference("model", "synthetic/historic").model_dump()
    forged["evidence_strength"] = "hub_resolved"
    with pytest.raises(ValueError):
        HubReference.model_validate(forged)


@pytest.mark.parametrize("status", ["unknown", "current"])
def test_limit_an_unchecked_dataset_does_not_flag(tmp_path: Path, status: str) -> None:
    write_facet(tmp_path, DatasetProvenanceFacet(name="corpus", status=status))
    results = check_contamination(tmp_path, None)
    assert [r.status for r in results] == [status]
    assert is_flagged(results) is False


# -- sealed evidence, verified offline -----------------------------------------


def _nova(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "from novafabric.cli.main import app; app()", *args],
        capture_output=True,
        text=True,
        input=stdin,
        timeout=240,
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _capture(home: Path, code: str) -> Path:
    run = _nova("capture", "--", sys.executable, "-c", code)
    assert run.returncode == 0, run.stderr
    (capsule,) = [p.parent for p in home.rglob("capsule.yaml")]
    return capsule


def test_limit_a_bare_sha256_printed_by_the_workload_is_redacted(home: Path) -> None:
    """A receipt's file digests are bare hex, which the secret scanner reads as an API key."""
    printed = json.dumps(attach_hub_references({}, [_resolve()]))
    capsule = _capture(home, f"print({printed!r})")
    stored = (capsule / "outputs" / "stdout.txt").read_text()
    assert _sha(FILES["model.safetensors"]) not in stored
    assert "[REDACTED:together-api-key]" in stored
    with pytest.raises(InvalidHubReferenceError):
        references_from_manifest(json.loads(stored))


def _identity(root: Path, name: str) -> list[str]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_path, cert_path = root / f"{name}.key", root / f"{name}.crt"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return ["--key", str(key_path), "--cert", str(cert_path)]


@pytest.fixture
def signed(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Capture unsealed, attach the receipt, then seal it by maker and checker."""
    capsule = _capture(home, "pass")
    _write_files(home, FILES)
    ref = _resolve("main")
    for name in LFS:
        ref = verify_local_file(ref, name, home / name)
    path = capsule / "capsule.yaml"
    manifest = attach_hub_references(yaml.safe_load(path.read_text()), [ref])
    path.write_text(yaml.safe_dump(manifest, sort_keys=False))
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")  # throwaway test identities
    maker, checker = _identity(home, "maker"), _identity(home, "checker")
    policy = _nova(
        "policy", "sign", *_identity(home, "policy"),
        "--proposer-subjects", "maker", "--approver-subjects", "checker",
    )
    assert policy.returncode == 0, policy.stdout + policy.stderr
    made = _nova("seal", "propose", str(capsule), "-j", "synthetic provenance validation",
                 "--data-dir", str(home / "promote"), *maker)
    assert made.returncode == 0, made.stdout + made.stderr
    found = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", made.stdout)
    assert found, made.stdout
    approved = _nova(
        "seal", "approve", found.group(), "--capsule-id", str(capsule),
        "--data-dir", str(home / "promote"),
        *checker, stdin="y\n",
    )
    assert approved.returncode == 0, approved.stdout + approved.stderr
    return capsule


def _verify_offline(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("verification opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    result = CliRunner().invoke(app, ["seal", "verify", str(capsule), "--insecure-self-signed",
                                      "--data-dir", str(capsule.parents[2] / "promote")])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert result.exit_code in (0, 10), result.output
    return result.exit_code


def test_a_receipt_attached_before_maker_checker_sealing_verifies_offline(
    signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _verify_offline(signed, monkeypatch) == 0
    (ref,) = references_from_manifest(yaml.safe_load((signed / "capsule.yaml").read_text()))
    assert (ref.evidence_strength, ref.resolved_sha) == ("local_bytes_verified", SHA_A)


def test_editing_the_signed_receipt_fails_verification(
    signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = signed / "capsule.yaml"
    path.write_text(path.read_text().replace(SHA_A, SHA_B))
    assert _verify_offline(signed, monkeypatch) == 10


def test_limit_attaching_a_receipt_after_a_sealed_capture_breaks_the_seal(home: Path) -> None:
    assert _nova("seal", "init").returncode == 0
    capsule = _capture(home, "pass")
    assert CliRunner().invoke(app, ["verify", str(capsule)]).exit_code == 0
    path = capsule / "capsule.yaml"
    manifest = attach_hub_references(yaml.safe_load(path.read_text()), [_resolve()])
    assert EXTENSION_KEY in manifest["extensions"]
    path.write_text(yaml.safe_dump(manifest, sort_keys=False))
    assert CliRunner().invoke(app, ["verify", str(capsule)]).exit_code == 1


def test_limit_maker_checker_verification_covers_the_manifest_only(
    signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``capsule.yaml`` records each file's digest; ``seal verify`` does not re-check them."""
    (signed / "outputs" / "stderr.txt").write_text("changed after signing")
    assert _verify_offline(signed, monkeypatch) == 0
