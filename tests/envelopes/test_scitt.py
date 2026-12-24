"""Evidence Bundles as SCITT Signed Statements (experimental)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_public_key,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.envelopes import _cbor
from novafabric.envelopes.scitt import (
    ALG_EDDSA,
    CONTENT_TYPE,
    MAX_STATEMENT_BYTES,
    STATEMENT_TYPE,
    ScittError,
    sign_evidence_bundle,
    verify_signed_statement,
)
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair

_ISSUER = "https://issuer.example"
_PAYLOAD_TYPE = "https://novafabric.ai/scitt/evidence-bundle-reference/v0"
_EARLIER_PAYLOAD_TYPE = "https://novafabric.io/scitt/evidence-bundle-reference/v0"


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, LocalSigner]:
    root = tmp_path_factory.mktemp("scitt")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        capsule = (
            CaptureOrchestrator(base_dir=root / "runs")
            .run(command=[sys.executable, "-c", "print('hi')"])
            .capsule_dir
        )
        private, _ = generate_keypair(root / "keys")
        signer = LocalSigner(private)
        bundle = EvidenceBundleBuilder(capsule, signer, root / "bundle.zip").build()
    finally:
        mp.undo()
    return bundle, signer


def test_round_trip_verifies_offline(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    result = verify_signed_statement(statement, public_pem=signer.public_pem, bundle_path=bundle)
    assert result.issuer == _ISSUER
    assert result.subject == f"urn:novafabric:evidence-bundle:{result.payload['bundle_id']}"
    assert result.payload["type"] == STATEMENT_TYPE
    assert result.key_id == signer.keyid.encode()
    assert result.bundle_checked
    assert result.unverified_receipts == 0


def test_statement_is_cose_sign1_with_required_headers(
    built: tuple[Path, LocalSigner],
) -> None:
    bundle, signer = built
    item = _cbor.decode(sign_evidence_bundle(bundle, signer, issuer=_ISSUER, subject="s"))
    assert item.number == 18
    protected, unprotected, payload, signature = item.value
    header = _cbor.decode(protected)
    assert header[1] == -19
    assert header[3] == CONTENT_TYPE
    assert header[15] == {1: _ISSUER, 2: "s"}
    assert unprotected == {}
    assert len(signature) == 64
    # Reference only: no capsule content travels in the statement.
    assert b"model-calls" not in payload


def test_eddsa_algorithm_is_accepted(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER, algorithm=ALG_EDDSA)
    verify_signed_statement(statement, public_pem=signer.public_pem)


def test_wrong_key_is_refused(built: tuple[Path, LocalSigner], tmp_path: Path) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    other, _ = generate_keypair(tmp_path / "other")
    with pytest.raises(ScittError, match="signature"):
        verify_signed_statement(statement, public_pem=LocalSigner(other).public_pem)


def test_tampered_payload_is_refused(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    tampered = statement.replace(b'"bundle_id"', b'"bundle_iD"', 1)
    assert tampered != statement
    with pytest.raises(ScittError, match="signature"):
        verify_signed_statement(tampered, public_pem=signer.public_pem)


def test_another_bundle_is_refused(built: tuple[Path, LocalSigner], tmp_path: Path) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    # Same members, different archive bytes: not the file that was signed.
    copy = tmp_path / "copy.zip"
    with zipfile.ZipFile(bundle) as src, zipfile.ZipFile(copy, "w", zipfile.ZIP_STORED) as out:
        for name in src.namelist():
            out.writestr(name, src.read(name))
    with pytest.raises(ScittError, match="not the one"):
        verify_signed_statement(statement, public_pem=signer.public_pem, bundle_path=copy)


def test_a_broken_bundle_is_never_signed(tmp_path: Path) -> None:
    private, _ = generate_keypair(tmp_path / "keys")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(ScittError, match="not a verifiable"):
        sign_evidence_bundle(bad, LocalSigner(private), issuer=_ISSUER)
    with pytest.raises(ScittError, match="cannot open"):
        sign_evidence_bundle(tmp_path / "absent.zip", LocalSigner(private), issuer=_ISSUER)


def test_empty_issuer_and_unknown_algorithm_are_refused(
    built: tuple[Path, LocalSigner],
) -> None:
    bundle, signer = built
    with pytest.raises(ScittError, match="issuer"):
        sign_evidence_bundle(bundle, signer, issuer="")
    with pytest.raises(ScittError, match="algorithm"):
        sign_evidence_bundle(bundle, signer, issuer=_ISSUER, algorithm=-7)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xd2\x84",  # truncated COSE_Sign1
        b"\x81" * 100 + b"\x00",  # too deep
        b"\xa2\x01\x01\x01\x02",  # duplicate map key
        b"\x9f\xff",  # indefinite length
        b"\x00\x00",  # trailing byte
        b"\xfb" + b"\x00" * 8,  # float
        b"\x9b" + b"\xff" * 8,  # absurd array length
        b"\x00" * (1024 * 1024 + 1),
    ],
)
def test_hostile_input_raises_scitt_error(data: bytes, tmp_path: Path) -> None:
    private, _ = generate_keypair(tmp_path / "keys")
    with pytest.raises(ScittError):
        verify_signed_statement(data, public_pem=LocalSigner(private).public_pem)


@pytest.mark.parametrize(
    ("value", "encoded"),
    [
        (23, "17"),
        (24, "1818"),
        (-19, "32"),
        (1000, "1903e8"),
        (b"\x01\x02", "420102"),
        ("a", "6161"),
        ([1, [2, 3]], "8201820203"),
        ({2: 1, 1: 2}, "a201020201"),
        (_cbor.Tag(18, []), "d280"),
    ],
)
def test_cbor_matches_rfc8949_encodings(value: object, encoded: str) -> None:
    assert _cbor.encode(value).hex() == encoded
    assert _cbor.decode(bytes.fromhex(encoded)) == value


def _unsigned(header: dict[int, object]) -> bytes:
    """A well-formed COSE_Sign1 whose signature nothing has checked yet."""
    return _cbor.encode(_cbor.Tag(18, [_cbor.encode(header), {}, b"{}", b"x" * 64]))


@pytest.mark.parametrize("label", [[1], {1: 1}, "alg", True], ids=["list", "map", "text", "bool"])
def test_a_crit_label_of_any_type_is_refused_as_a_scitt_error(
    built: tuple[Path, LocalSigner], label: object
) -> None:
    signer = built[1]
    with pytest.raises(ScittError, match="critical"):
        verify_signed_statement(
            _unsigned({1: -19, 2: [label]}), public_pem=signer.public_pem
        )


_LEAVES = st.one_of(
    st.integers(-(2**31), 2**31),
    st.booleans(),
    st.none(),
    st.text(max_size=8),
    st.binary(max_size=8),
)
_VALUES = st.recursive(
    _LEAVES,
    lambda child: st.one_of(
        st.lists(child, max_size=3),
        st.dictionaries(st.integers(-5, 20), child, max_size=3),
    ),
    max_leaves=8,
)


@settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(rest=st.dictionaries(st.sampled_from([2, 3, 4, 15, 394]), _VALUES))
def test_no_unsigned_header_escapes_as_anything_but_a_scitt_error(
    built: tuple[Path, LocalSigner], rest: dict[int, object]
) -> None:
    # A supported algorithm, so the checks after the first one are reached.
    with pytest.raises(ScittError):
        verify_signed_statement(_unsigned({1: -19, **rest}), public_pem=built[1].public_pem)


@given(statement=st.binary(max_size=200))
@settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_no_byte_string_escapes_as_anything_but_a_scitt_error(
    built: tuple[Path, LocalSigner], statement: bytes
) -> None:
    with pytest.raises(ScittError):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


def _signed_with_crit(
    built: tuple[Path, LocalSigner],
    crit: list[object],
    extra: dict[int, object] | None = None,
    body: bytes | None = None,
) -> bytes:
    """A statement signed by the trusted key, carrying *crit* in its protected header."""
    bundle, signer = built
    real = _cbor.decode(sign_evidence_bundle(bundle, signer, issuer=_ISSUER, subject="s"))
    protected, _, payload, _ = real.value
    payload = payload if body is None else body
    header = _cbor.encode({**_cbor.decode(protected), 2: crit, **(extra or {})})
    signature = signer.sign(_cbor.encode(["Signature1", header, b"", payload]))
    return _cbor.encode(_cbor.Tag(18, [header, {}, payload, signature]))


def test_a_signed_statement_may_mark_understood_headers_critical(
    built: tuple[Path, LocalSigner],
) -> None:
    statement = _signed_with_crit(built, [3, 15])
    assert verify_signed_statement(statement, public_pem=built[1].public_pem).subject == "s"


def test_an_empty_crit_array_is_refused(built: tuple[Path, LocalSigner]) -> None:
    # RFC 9052 section 3.1: when present, the array has at least one value.
    with pytest.raises(ScittError, match="critical"):
        verify_signed_statement(_signed_with_crit(built, []), public_pem=built[1].public_pem)


def test_an_unsupported_label_marked_critical_is_refused(
    built: tuple[Path, LocalSigner],
) -> None:
    """RFC 9052 section 3.1: a critical header the verifier does not process is fatal."""
    statement = _signed_with_crit(built, [99], {99: "extension"})
    with pytest.raises(ScittError, match="critical"):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


def test_a_deeply_nested_payload_is_a_scitt_error(built: tuple[Path, LocalSigner]) -> None:
    """The JSON parser raises RecursionError, which is not a ValueError."""
    statement = _signed_with_crit(built, [3], body=b"[" * 200_000 + b"]" * 200_000)
    with pytest.raises(ScittError, match="not JSON"):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


def test_the_payload_type_is_under_the_registered_domain(
    built: tuple[Path, LocalSigner],
) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    result = verify_signed_statement(statement, public_pem=signer.public_pem)
    assert result.payload["type"] == STATEMENT_TYPE == _PAYLOAD_TYPE


def _with_payload_type(built: tuple[Path, LocalSigner], payload_type: object) -> bytes:
    """A statement signed by the trusted key, whose payload names *payload_type*."""
    bundle, signer = built
    real = _cbor.decode(sign_evidence_bundle(bundle, signer, issuer=_ISSUER, subject="s"))
    reference = {**json.loads(real.value[2]), "type": payload_type}
    return _signed_with_crit(built, [3], body=json.dumps(reference).encode())


def test_a_statement_signed_with_the_earlier_payload_type_still_verifies(
    built: tuple[Path, LocalSigner],
) -> None:
    bundle, signer = built
    result = verify_signed_statement(
        _with_payload_type(built, _EARLIER_PAYLOAD_TYPE),
        public_pem=signer.public_pem,
        bundle_path=bundle,
    )
    assert result.payload["type"] == _EARLIER_PAYLOAD_TYPE


@pytest.mark.parametrize(
    "payload_type",
    [
        "https://novafabric.ai/scitt/evidence-bundle-reference/v1",
        "http://novafabric.ai/scitt/evidence-bundle-reference/v0",
        [_PAYLOAD_TYPE],
        None,
    ],
    ids=["later-version", "other-scheme", "list", "null"],
)
def test_any_other_payload_type_is_refused(
    built: tuple[Path, LocalSigner], payload_type: object
) -> None:
    statement = _with_payload_type(built, payload_type)
    with pytest.raises(ScittError, match="not an Evidence Bundle reference"):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


@pytest.mark.parametrize(
    ("issuer", "subject", "match"),
    [
        (_ISSUER, "", "subject must not be empty"),
        ("\udcff", None, "valid UTF-8"),
        (_ISSUER, "\udcff", "valid UTF-8"),
        ("a" * MAX_STATEMENT_BYTES, None, "larger than"),
    ],
    ids=["empty-subject", "surrogate-issuer", "surrogate-subject", "oversize"],
)
def test_signing_refuses_claims_it_could_not_honour(
    built: tuple[Path, LocalSigner], issuer: str, subject: str | None, match: str
) -> None:
    bundle, signer = built
    with pytest.raises(ScittError, match=match):
        sign_evidence_bundle(bundle, signer, issuer=issuer, subject=subject)


def _damaged(bundle: Path, out: Path, *, how: str) -> Path:
    """A copy of *bundle* that ``zipfile`` rejects with something other than BadZipFile."""
    raw = bytearray(bundle.read_bytes())
    with zipfile.ZipFile(bundle) as zf:
        target = next(i.filename for i in zf.infolist() if i.filename != "manifest.json")
    entry = raw.find(b"PK\x01\x02")
    while raw[entry + 46 : entry + 46 + len(target)] != target.encode():
        entry = raw.find(b"PK\x01\x02", entry + 4)
    if how == "encrypted":
        raw[entry + 8] |= 1  # general purpose bit 0
    else:
        raw[entry + 6] = 99  # "version needed to extract"
    out.write_bytes(bytes(raw))
    return out


@pytest.mark.parametrize("how", ["encrypted", "future-version"])
def test_an_archive_zipfile_cannot_read_is_a_scitt_error(
    built: tuple[Path, LocalSigner], tmp_path: Path, how: str
) -> None:
    bundle, signer = built
    bad = _damaged(bundle, tmp_path / "bad.zip", how=how)
    with pytest.raises(ScittError, match="not a verifiable"):
        sign_evidence_bundle(bad, signer, issuer=_ISSUER)
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    with pytest.raises(ScittError, match="not a verifiable"):
        verify_signed_statement(statement, public_pem=signer.public_pem, bundle_path=bad)


def test_an_encrypted_member_is_named_unreadable_not_modified(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    bundle, signer = built
    bad = _damaged(bundle, tmp_path / "bad.zip", how="encrypted")

    with pytest.raises(ScittError) as caught:
        sign_evidence_bundle(bad, signer, issuer=_ISSUER)

    assert "cannot read member(s)" in str(caught.value)
    assert "README.md" in str(caught.value)
    assert "modified" not in str(caught.value)


# ── each remaining check of the verifier, one statement per check ──────────────


def _resigned(
    built: tuple[Path, LocalSigner],
    *,
    header: dict[int, object] | None = None,
    drop: int | None = None,
    reference: dict[str, object] | None = None,
    unprotected: dict[int, object] | None = None,
    tag: int = 18,
) -> bytes:
    """A real statement with one thing changed, signed again by the trusted key."""
    bundle, signer = built
    real = _cbor.decode(sign_evidence_bundle(bundle, signer, issuer=_ISSUER, subject="s"))
    fields = {**_cbor.decode(real.value[0]), **(header or {})}
    if drop is not None:
        del fields[drop]
    protected = _cbor.encode(fields)
    payload = json.dumps({**json.loads(real.value[2]), **(reference or {})}).encode()
    signature = signer.sign(_cbor.encode(["Signature1", protected, b"", payload]))
    return _cbor.encode(_cbor.Tag(tag, [protected, unprotected or {}, payload, signature]))


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"tag": 98}, "not a tagged COSE_Sign1"),
        ({"drop": 15}, "CWT Claims header"),
        ({"header": {15: {1: _ISSUER}}}, "text iss and sub"),
        ({"header": {15: {1: "", 2: "s"}}}, "text iss and sub"),
        ({"drop": 4}, "kid header"),
        ({"header": {4: "text-kid"}}, "kid header"),
        ({"header": {3: "application/json"}}, "unexpected content type"),
        ({"header": {1: -7}}, "unsupported COSE algorithm"),
    ],
)
def test_a_validly_signed_statement_is_still_checked(
    built: tuple[Path, LocalSigner], change: dict[str, object], match: str
) -> None:
    with pytest.raises(ScittError, match=match):
        verify_signed_statement(_resigned(built, **change), public_pem=built[1].public_pem)


@pytest.mark.parametrize(
    ("statement", "match"),
    [
        (_cbor.encode([b"", {}, b"", b""]), "not a tagged"),
        (_cbor.encode(_cbor.Tag(18, [b"", {}, b""])), "four elements"),
        (_cbor.encode(_cbor.Tag(18, [{}, {}, b"", b""])), "malformed COSE_Sign1 headers"),
        (_cbor.encode(_cbor.Tag(18, [b"", {}, None, b""])), "detached"),
        (_cbor.encode(_cbor.Tag(18, [b"", {}, "text", b""])), "payload or signature"),
        (_cbor.encode(_cbor.Tag(18, [b"", {}, b"", b""])), "malformed protected header"),
        (_cbor.encode(_cbor.Tag(18, [b"\x00", {}, b"", b""])), "not a map"),
    ],
)
def test_each_envelope_shape_is_refused_for_its_own_reason(
    built: tuple[Path, LocalSigner], statement: bytes, match: str
) -> None:
    with pytest.raises(ScittError, match=match):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


def test_an_unusable_public_key_is_a_scitt_error(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    with pytest.raises(ScittError, match="unusable public key"):
        verify_signed_statement(statement, public_pem=b"not a key")


def test_the_signed_manifest_hash_must_match_the_bundle(
    built: tuple[Path, LocalSigner],
) -> None:
    bundle, signer = built
    statement = _resigned(built, reference={"manifest_hash": "sha256:" + "0" * 64})
    with pytest.raises(ScittError, match="manifest hash"):
        verify_signed_statement(statement, public_pem=signer.public_pem, bundle_path=bundle)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("bundle_id", "another-bundle"),
        ("subjects", [{"run_id": "another-run", "capsule_hash": "sha256:" + "0" * 64}]),
        ("subjects", []),
        ("bundle_signer_fingerprints", []),
        ("bundle_members_signed", False),
        ("bundle_members_signed", 1),  # equals True in Python, but is not what was signed
    ],
    ids=["id", "other-subject", "no-subject", "no-signer", "members-false", "members-number"],
)
def test_each_signed_claim_about_the_bundle_must_match_it(
    built: tuple[Path, LocalSigner], field: str, value: object
) -> None:
    bundle, signer = built
    statement = _resigned(built, reference={field: value})
    with pytest.raises(ScittError, match=f"signed {field} differs"):
        verify_signed_statement(statement, public_pem=signer.public_pem, bundle_path=bundle)


def test_a_validly_signed_statement_over_the_size_limit_is_refused(
    built: tuple[Path, LocalSigner],
) -> None:
    # Padded in the unprotected header, so only the size bound can refuse it.
    padded = _resigned(built, unprotected={394: [b"x" * MAX_STATEMENT_BYTES]})
    with pytest.raises(ScittError, match="larger than"):
        verify_signed_statement(padded, public_pem=built[1].public_pem)


def test_receipts_are_counted_and_never_verified(built: tuple[Path, LocalSigner]) -> None:
    signer = built[1]
    two = _resigned(built, unprotected={394: [b"not a receipt", b"nor this"]})
    assert verify_signed_statement(two, public_pem=signer.public_pem).unverified_receipts == 2
    odd = _resigned(built, unprotected={394: 7})
    assert verify_signed_statement(odd, public_pem=signer.public_pem).unverified_receipts == 0


def _der_fingerprint(public_pem: bytes) -> str:
    """The bundle's key fingerprint: over the DER key, unlike ``kid`` (over the PEM)."""
    der = load_pem_public_key(public_pem).public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )
    return "sha256:" + hashlib.sha256(der).hexdigest()


def test_the_payload_lists_what_the_bundle_holds(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    payload = verify_signed_statement(statement, public_pem=signer.public_pem).payload
    with zipfile.ZipFile(bundle) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    subjects = manifest["subject"]
    subjects = subjects if isinstance(subjects, list) else [subjects]
    assert payload == {
        "type": STATEMENT_TYPE,
        "bundle_id": manifest["bundle_id"],
        "bundle_sha256": "sha256:" + hashlib.sha256(bundle.read_bytes()).hexdigest(),
        "manifest_hash": manifest["manifest_hash"],
        "subjects": [
            {"run_id": s["run_id"], "capsule_hash": s["capsule_hash"]} for s in subjects
        ],
        "bundle_signer_fingerprints": [_der_fingerprint(signer.public_pem)],
        "bundle_members_signed": True,
    }


def test_a_bundle_that_fails_its_own_recipe_is_never_signed(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    bundle, signer = built
    added = tmp_path / "added.zip"
    added.write_bytes(bundle.read_bytes())
    with zipfile.ZipFile(added, "a") as zf:
        zf.writestr("extra.txt", "not in the manifest")
    with pytest.raises(ScittError, match="does not verify"):
        sign_evidence_bundle(added, signer, issuer=_ISSUER)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_refused_without_blocking(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    pipe = tmp_path / "pipe.zip"
    os.mkfifo(pipe)
    with pytest.raises(ScittError, match="not a regular file"):
        sign_evidence_bundle(pipe, built[1], issuer=_ISSUER)


# Built from the accepted spellings, so that each differs from one by exactly one thing.
@pytest.mark.parametrize(
    "payload_type",
    [
        _EARLIER_PAYLOAD_TYPE + "/",
        _EARLIER_PAYLOAD_TYPE.upper(),
        _EARLIER_PAYLOAD_TYPE.removesuffix("v0") + "v1",
        _PAYLOAD_TYPE + "/",
    ],
    ids=["earlier-slash", "earlier-upper-case", "earlier-version", "current-slash"],
)
def test_a_lookalike_payload_type_is_refused(
    built: tuple[Path, LocalSigner], payload_type: str
) -> None:
    statement = _with_payload_type(built, payload_type)
    with pytest.raises(ScittError, match="not an Evidence Bundle reference"):
        verify_signed_statement(statement, public_pem=built[1].public_pem)


@pytest.mark.parametrize("name", ["bundle\x00.zip", "bundle\ud800.zip"], ids=["nul", "surrogate"])
def test_a_path_the_system_cannot_express_is_a_scitt_error(
    built: tuple[Path, LocalSigner], tmp_path: Path, name: str
) -> None:
    bundle, signer = built
    with pytest.raises(ScittError, match="cannot open"):
        sign_evidence_bundle(tmp_path / name, signer, issuer=_ISSUER)
    statement = sign_evidence_bundle(bundle, signer, issuer=_ISSUER)
    with pytest.raises(ScittError, match="cannot open"):
        verify_signed_statement(
            statement, public_pem=signer.public_pem, bundle_path=tmp_path / name
        )
