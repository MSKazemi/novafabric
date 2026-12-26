"""A JSON object that names a member twice has no one reading, so a bundle holding one fails.

A parser keeps one of the two values and another reader may show the other, so what was
verified and what is displayed can differ.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import _golden_capsule as gc
import pytest
from fastapi.testclient import TestClient

from novafabric.compliance.export import _seal_guard
from novafabric.compliance.export.finance.retention_collect import (
    CorruptEvidenceError,
    read_bundle,
)
from novafabric.evidence.bundle import EvidenceBundleBuilder, _canonical_manifest_hash
from novafabric.evidence.bundle_verify import (
    BundleArchiveError,
    BundleVerification,
    verify_bundle_archive,
)
from novafabric.evidence.intoto import dsse_sign_payload
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.serve.app import create_app

RELEASED = Path(__file__).resolve().parents[1] / "fixtures" / "golden-bundle"
RUN_ENVELOPE = "attestations/run.intoto.json"
MEMBERS_ENVELOPE = "attestations/bundle.intoto.json"
SEAL = "run-capsule/.seal/manifest.dsse"

Members = dict[str, bytes]

_MARKED = b'"metadata": {"capture_incomplete": {"reason": "x"}}'
_LONG = b'"n": ' + b"9" * 5000
_REPEATED = "has a repeated key"
_TOO_LONG = "holds an integer of more than 4300 digits"


def _envelope(payload: bytes) -> bytes:
    return json.dumps({"payload": base64.b64encode(payload).decode()}).encode()


#: Stand-in seals and why each is refused.
SEAL_CASES: dict[str, tuple[bytes, str]] = {
    "envelope": (b'{"payload": "shown instead", ' + _envelope(b'{"metadata": {}}')[1:], _REPEATED),
    "payload": (_envelope(b"{" + _MARKED + b', "metadata": {}}'), _REPEATED),
    "payload-kept-unreadable": (
        _envelope(b"{" + _MARKED + b"}")[:-1] + b', "payload": 5}',
        _REPEATED,
    ),
    "long-integer": (_envelope(b"{" + _LONG + b"}"), _TOO_LONG),
    "long-integer-before-a-repeat": (
        _envelope(b"{" + _LONG + b", " + _MARKED + b', "metadata": {}}'),
        _TOO_LONG,
    ),
}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A current bundle, a legacy one, and one whose redaction proof repeats a key."""
    root = tmp_path_factory.mktemp("repeated-keys")
    golden = gc.materialise(gc.fixture_dirs()[0], root / "golden")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        private, public = generate_keypair(root / "keys")
        signer = LocalSigner(private)
        corrected = golden / "corrected"
        current = EvidenceBundleBuilder(corrected, signer, root / "current.zip").build()
        shadowed = root / "shadowed" / "corrected"
        shutil.copytree(corrected, shadowed, ignore=shutil.ignore_patterns(".seal"))
        proof = shadowed / "redaction-proof.json"
        proof.write_bytes(_shadow(proof.read_bytes(), "chain_hash"))
        proof_bundle = EvidenceBundleBuilder(shadowed, signer, root / "proof.zip").build()
        seals = {
            f"seal-{case}": _sealed_bundle(mp, root, corrected, signer, case)
            for case in SEAL_CASES
        }
        mp.setattr(EvidenceBundleBuilder, "_SIGN_MEMBERS", False)
        legacy = EvidenceBundleBuilder(corrected, signer, root / "legacy.zip").build()
    finally:
        mp.undo()
    return {
        "root": root,
        "pem": public.read_bytes(),
        "signer": signer,
        "current": current,
        "legacy": legacy,
        "proof": proof_bundle,
        **seals,
    }


def _sealed_bundle(
    mp: pytest.MonkeyPatch, root: Path, capsule: Path, signer: LocalSigner, where: str
) -> Path:
    """A bundle whose signer carried the stand-in seal ``SEAL_CASES[where]``.

    The seal is part of the signed capsule root, so only a signer can put it there.
    """
    seal = SEAL_CASES[where][0]
    copy = root / where / "corrected"
    shutil.copytree(capsule, copy, ignore=shutil.ignore_patterns(".seal"))
    (copy / ".seal").mkdir()
    (copy / SEAL.removeprefix("run-capsule/")).write_bytes(seal)
    with mp.context() as unchecked:
        unchecked.setattr(_seal_guard, "seal_is_valid_or_refuse", lambda *_a, **_k: False)
        # The stand-in seal covers no file, which an export has to be told to accept.
        return EvidenceBundleBuilder(
            copy, signer, root / f"seal-{where}.zip", allow_unsafe_skips=True
        ).build()


def _shadow(data: bytes, key: str) -> bytes:
    """The object *data* with *key* also named first, holding what a parser will drop."""
    body = data.lstrip()
    assert body.startswith(b"{")
    assert key in json.loads(data)
    return b"{" + json.dumps(key).encode() + b': "shown instead", ' + body[1:]


def _rewrite(built: dict[str, Any], source: str, name: str, edit: Callable[[Members], None]) -> Path:
    with zipfile.ZipFile(built[source]) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    edit(members)
    out: Path = built["root"] / f"{name}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for member, data in members.items():
            zf.writestr(member, data)
    return out


def _relist(members: Members, changed: str) -> None:
    """Write *changed*'s size and digest back, as anyone can: the manifest is unsigned."""
    manifest = json.loads(members["manifest.json"])
    digest = "sha256:" + hashlib.sha256(members[changed]).hexdigest()
    listed = [e for e in manifest["artifacts"] if e["path"] == changed]
    if not listed:
        listed = [{"path": changed}]
        manifest["artifacts"] += listed
    for entry in listed:
        entry.update(sha256=digest, size_bytes=len(members[changed]))
    for entry in manifest["attestations"]:
        if entry["path"] == changed:
            entry["sha256"] = digest
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    members["manifest.json"] = json.dumps(manifest).encode()


def _verify(path: Path, pem: bytes) -> BundleVerification:
    with zipfile.ZipFile(path) as zf:
        return verify_bundle_archive(zf, trusted_public_pems=[pem])


def _refusal(path: Path, pem: bytes) -> str:
    """Why the bundle fails; a bundle that verifies fails the test."""
    try:
        outcome = _verify(path, pem)
    except BundleArchiveError as exc:
        return str(exc)
    assert not outcome.ok, f"accepted with fully_verified={outcome.fully_verified}"
    return "\n".join(outcome.problems())


@pytest.mark.parametrize(
    "edit",
    [
        lambda raw: _shadow(raw, "subject"),
        lambda raw: raw.replace(b'"sha256":', b'"sha256": "shown instead", "sha256":', 1),
    ],
    ids=["top-level", "nested"],
)
def test_a_repeated_key_in_manifest_json_is_refused(
    built: dict[str, Any], edit: Callable[[bytes], bytes], request: pytest.FixtureRequest
) -> None:
    def change(members: Members) -> None:
        members["manifest.json"] = edit(members["manifest.json"])

    bundle = _rewrite(built, "current", f"manifest-{request.node.callspec.id}", change)

    assert "manifest.json is not valid JSON: a key is repeated" in _refusal(bundle, built["pem"])


@pytest.mark.parametrize(
    ("source", "envelope"),
    [("current", MEMBERS_ENVELOPE), ("legacy", RUN_ENVELOPE)],
    ids=["members-statement", "run-statement"],
)
def test_a_repeated_key_in_an_envelope_is_refused(
    built: dict[str, Any], source: str, envelope: str
) -> None:
    def change(members: Members) -> None:
        members[envelope] = _shadow(members[envelope], "payloadType")
        _relist(members, envelope)

    bundle = _rewrite(built, source, f"envelope-{source}", change)

    assert "a key is repeated" in _refusal(bundle, built["pem"])


def test_a_repeated_key_in_a_signed_statement_is_refused(built: dict[str, Any]) -> None:
    def change(members: Members) -> None:
        envelope = json.loads(members[RUN_ENVELOPE])
        statement = _shadow(base64.b64decode(envelope["payload"]), "predicate")
        signed = dsse_sign_payload(statement, envelope["payloadType"], built["signer"])
        members[RUN_ENVELOPE] = json.dumps(signed).encode()
        members["signatures/run.sig"] = base64.b64decode(signed["signatures"][0]["sig"])
        _relist(members, RUN_ENVELOPE)
        _relist(members, "signatures/run.sig")

    bundle = _rewrite(built, "legacy", "statement", change)

    assert "a key is repeated" in _refusal(bundle, built["pem"])


def test_a_repeated_key_in_the_redaction_proof_is_refused(built: dict[str, Any]) -> None:
    assert "a key is repeated" in _refusal(built["proof"], built["pem"])


@pytest.mark.parametrize("case", SEAL_CASES)
def test_a_sealed_manifest_without_one_reading_is_refused(
    built: dict[str, Any], case: str
) -> None:
    refusal = _refusal(built[f"seal-{case}"], built["pem"])

    assert f"{SEAL} {SEAL_CASES[case][1]}; not checked" in refusal


def test_the_retention_collector_refuses_a_repeated_key_in_manifest_json(tmp_path: Path) -> None:
    # It reads the manifest without verifying the bundle.
    bundle = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("manifest.json", '{"subject": {"run_id": "a"}, "subject": {"run_id": "b"}}')

    with pytest.raises(CorruptEvidenceError, match="a key is repeated"):
        read_bundle(bundle)


@pytest.mark.parametrize("repeated", ["envelope", "statement"])
def test_the_detail_route_shows_nothing_of_a_document_that_repeats_a_key(
    built: dict[str, Any], repeated: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    statement = b'{"predicateType": "shown", "predicateType": "kept"}'
    if repeated == "envelope":
        statement = b'{"predicateType": "shown"}'
    envelope = _envelope(statement)
    if repeated == "envelope":
        envelope = b'{"payload": "", ' + envelope[1:]

    def change(members: Members) -> None:
        members[RUN_ENVELOPE] = envelope

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    shutil.copy(
        _rewrite(built, "current", f"detail-{repeated}", change), evidence / "shown.zip"
    )
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence))
    client = TestClient(create_app(token="test-token", capsule_dir=tmp_path, db_path=None))

    reply = client.get(
        "/api/evidence/shown",
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer test-token"},
    )

    assert reply.status_code == 200
    assert reply.json()["dsse_statement"] == {}
    if repeated == "envelope":
        assert reply.json()["dsse_envelope"] == {}


@pytest.mark.parametrize("release", ["v0.106.0", "v0.122.0"])
def test_a_bundle_from_an_earlier_release_still_verifies(release: str) -> None:
    pem = (RELEASED / release / "signer.pub").read_bytes()

    outcome = _verify(RELEASED / release / "bundle.zip", pem)

    assert outcome.ok, outcome.problems()
    assert outcome.signer_trust == "anchored"


def test_a_repeated_key_in_the_pq_sidecar_is_refused(tmp_path: Path) -> None:
    mldsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
    from cryptography.hazmat.primitives import serialization

    from novafabric.evidence.pq_signature import (
        PqSigner,
        sidecar_path,
        sign_bundle,
        verify_bundle_pq,
    )

    key = mldsa.MLDSA65PrivateKey.generate()
    private, public = tmp_path / "pq.pem", tmp_path / "pq.pub.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    bundle = tmp_path / "bundle.zip"
    bundle.write_bytes(b"bundle bytes")
    sign_bundle(bundle, PqSigner(private))
    sidecar = sidecar_path(bundle)
    sidecar.write_bytes(_shadow(sidecar.read_bytes(), "payloadType"))

    assert not verify_bundle_pq(bundle, public).ok
