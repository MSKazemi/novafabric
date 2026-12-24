"""The Agent Card extension that points at an Evidence Bundle (experimental)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.a2a.evidence_extension import (
    EXTENSION_URI,
    MAX_CARD_BYTES,
    MAX_EXTENSIONS,
    EvidenceClaim,
    EvidenceExtensionError,
    build_evidence_extension,
    read_evidence_extension,
    verify_evidence_claim,
)
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair

_DIGEST = "sha256:" + "ab" * 32
_URL = "https://agents.example.com/evidence/bundle.zip"


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, LocalSigner]:
    root = tmp_path_factory.mktemp("a2a-evidence")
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


def _card(*extensions: Any) -> bytes:
    return json.dumps(
        {"name": "planner", "capabilities": {"extensions": list(extensions)}}
    ).encode()


def _entry(**params: Any) -> dict[str, Any]:
    return {"uri": EXTENSION_URI, "params": {"bundle_sha256": _DIGEST, **params}}


def test_build_read_verify_round_trip(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    entry = build_evidence_extension(bundle, bundle_url=_URL)
    claim = read_evidence_extension(_card({"uri": "https://example.com/other/v1"}, entry))
    digest = "sha256:" + hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert claim == EvidenceClaim(bundle_sha256=digest, bundle_url=_URL)
    outcome = verify_evidence_claim(claim, bundle, trusted_public_pems=[signer.public_pem])
    assert outcome.fully_verified
    assert outcome.signer_trust == "anchored"


def test_entry_holds_only_the_declared_fields(built: tuple[Path, LocalSigner]) -> None:
    bundle, _ = built
    entry = build_evidence_extension(bundle)
    # ``required`` is a default value, which A2A leaves out of a card before signing.
    assert set(entry) == {"uri", "description", "params"}
    assert set(entry["params"]) == {"bundle_sha256"}
    text = json.dumps(entry)
    assert str(bundle.parent) not in text
    assert bundle.name not in text
    assert EXTENSION_URI == "https://novafabric.ai/a2a/evidence/v0"


def test_build_refuses_a_bundle_that_does_not_verify(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    damaged = tmp_path / "damaged.zip"
    damaged.write_bytes(built[0].read_bytes() + b"extra")
    with pytest.raises(EvidenceExtensionError):
        build_evidence_extension(damaged)
    with pytest.raises(EvidenceExtensionError):
        build_evidence_extension(tmp_path / "absent.zip")
    with pytest.raises(EvidenceExtensionError, match="not a regular file"):
        build_evidence_extension(tmp_path)


def test_verify_refuses_another_bundle(built: tuple[Path, LocalSigner]) -> None:
    bundle, signer = built
    with pytest.raises(EvidenceExtensionError, match="not the one the card names"):
        verify_evidence_claim(
            EvidenceClaim(_DIGEST, None), bundle, trusted_public_pems=[signer.public_pem]
        )


def test_verify_needs_a_key_the_reader_trusts(
    built: tuple[Path, LocalSigner], tmp_path: Path
) -> None:
    bundle, _ = built
    claim = read_evidence_extension(_card(build_evidence_extension(bundle)))
    assert claim is not None
    with pytest.raises(EvidenceExtensionError, match="trusted"):
        verify_evidence_claim(claim, bundle, trusted_public_pems=[])
    # An empty generator or map is true, and must not count as a trust list either.
    for none in ((k for k in ()), map(bytes, [])):
        with pytest.raises(EvidenceExtensionError, match="trusted"):
            verify_evidence_claim(claim, bundle, trusted_public_pems=none)  # type: ignore[arg-type]
    other = LocalSigner(generate_keypair(tmp_path / "other")[0])
    with pytest.raises(EvidenceExtensionError, match="not a trusted key"):
        verify_evidence_claim(claim, bundle, trusted_public_pems=[other.public_pem])


@pytest.mark.parametrize(
    "url",
    [
        "file:///home/alice/bundle.zip",
        "/home/alice/bundle.zip",
        "http://agents.example.com/b.zip",
        "https://alice:pw@agents.example.com/b.zip",
        "https://agents.example.com/b.zip?sig=1",
        "https://agents.example.com/b.zip?",
        "https://agents.example.com/b.zip#part",
        "https://localhost/b.zip",
        "https://build-host/b.zip",
        "https://nas.local/b.zip",
        "https://localhost.localdomain/b.zip",
        "https://files.corp/b.zip",
        "https://NAS.Home/b.zip",
        "https://files.intranet/b.zip",
        "https://files.private/b.zip",
        "https://127.0.0.1/b.zip",
        "https://127.1/b.zip",
        "https://127.0x1/b.zip",
        "https://[::1]/b.zip",
        "https://agents.example.com:99999/b.zip",
        "https://agents.example.com/a b.zip",
        "https://agents.example.com\\@evil.example/b.zip",
        "https://agents.example.com/b.zip\n",
        "https://agents.example.com/" + "AKIA" + "Q3EGR5TUVWXYZ234" + "/b.zip",
        "https://agents.example.com/%41KIA" + "Q3EGR5TUVWXYZ234" + "/b.zip",
        "https://agents.example.com/%2541KIA" + "Q3EGR5TUVWXYZ234" + "/b.zip",
        "https://agents.example.com/b%" + "25" * 20 + "41.zip",  # encoded more often than is read
        "https://agents.example.com/b.zip;v=1",
        "https://agents.example.com/b.zip%3Bsig=Q3EGR5",
        "https://agents.example.com/token=Q3EGR5/b.zip",
        "https://agents.example.com/a=1,Access_Token=Q3EGR5/b.zip",
        "https://agents.example.com/user[password]%253DQ3EGR5/b.zip",
        "https://agents.example.com/X-Amz-Signature=Q3EGR5/b.zip",
        "https://agents.example.com/" + "a" * 2048,
        "",
        7,
    ],
)
def test_unsafe_url_is_refused_by_builder_and_reader(
    built: tuple[Path, LocalSigner], url: Any
) -> None:
    with pytest.raises(EvidenceExtensionError) as refused:
        build_evidence_extension(built[0], bundle_url=url)
    with pytest.raises(EvidenceExtensionError):
        read_evidence_extension(_card(_entry(bundle_url=url)))
    # A refused address may hold a credential, so the message never repeats it.
    assert "alice" not in str(refused.value)
    assert "Q3EGR5" not in str(refused.value)


def test_url_that_contains_the_digest_is_accepted() -> None:
    url = f"https://agents.example.com:8443/evidence/{_DIGEST[7:]}.zip"
    claim = read_evidence_extension(_card(_entry(bundle_url=url)))
    assert claim == EvidenceClaim(_DIGEST, url)
    # Only the entry's own digest is exempt from the secret check.
    with pytest.raises(EvidenceExtensionError, match="secret"):
        read_evidence_extension(_card(_entry(bundle_url=url.replace("ab" * 32, "4f9c" * 16))))


@pytest.mark.parametrize(
    "path", ["year=2026/design=2/b.zip", "tokens/b.zip", "caf%C3%A9/100%25/b.zip", "a=/=b//b.zip"]
)
def test_url_with_an_ordinary_path_is_accepted(path: str) -> None:
    url = f"https://agents.example.com/{path}"
    assert read_evidence_extension(_card(_entry(bundle_url=url))) == EvidenceClaim(_DIGEST, url)


@pytest.mark.parametrize(
    "card",
    [b"{}", b'{"capabilities": {}}', _card(), _card({"uri": "https://example.com/other/v1"})],
)
def test_card_without_the_extension_makes_no_claim(card: bytes) -> None:
    assert read_evidence_extension(card) is None


@pytest.mark.parametrize(
    "card",
    [
        b"not json",
        b"\xff",
        b"[]",
        b'{"capabilities": []}',
        b'{"capabilities": {"extensions": {}}}',
        b'{"name": "a", "name": "b"}',
        b'{"x": ' + b"[" * 600 + b"]" * 600 + b"}",
        b'{"x": ' + b"[" * 200_000 + b"]" * 200_000 + b"}",
        b" " * (MAX_CARD_BYTES + 1),
        _card("text"),
        _card(*[{"uri": "https://example.com/o/v1"}] * (MAX_EXTENSIONS + 1)),
        _card(_entry(), _entry()),
        _card({"uri": EXTENSION_URI}),
        _card({"uri": EXTENSION_URI, "params": []}),
        _card({"uri": EXTENSION_URI, "params": {}}),
        _card(_entry(bundle_sha256="ab" * 32)),
        _card(_entry(bundle_sha256=_DIGEST.upper())),
        _card(_entry(bundle_sha256=_DIGEST + "\n")),
        _card(_entry(bundle_sha256=None)),
        _card(_entry(bundle_url=None)),
        _card({**_entry(), "required": True}),
        _card({**_entry(), "required": 0}),
    ],
)
def test_malformed_card_is_refused(card: bytes) -> None:
    with pytest.raises(EvidenceExtensionError):
        read_evidence_extension(card)


def test_required_false_and_unknown_params_are_accepted_and_not_reported() -> None:
    claim = read_evidence_extension(_card({**_entry(verified=True), "required": False}))
    assert claim == EvidenceClaim(_DIGEST, None)
    assert not hasattr(claim, "verified")
