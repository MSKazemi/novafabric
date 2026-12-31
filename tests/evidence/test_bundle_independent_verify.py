"""Verify a complete Evidence Bundle offline with tools NovaFabric did not write.

NovaFabric only *produces* the bundle here. Every check uses ``unzip``, ``sha256sum``,
``jq``, ``openssl`` and the ``securesystemslib`` DSSE implementation, never
``novafabric.evidence.bundle_verify``; the constants are written out so that a producer
that drifts from them fails.

The checks are split on purpose. ``STOCK`` checks hand the bundle's bytes to a tool as
they are. ``RECIPE`` checks need knowledge of NovaFabric's layout (the bundle README's
recipe): stock tools can hash the pieces but cannot know what to hash. The capsule root
is a Merkle tree no stock tool computes, so it is code in this file.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from _golden_capsule import materialise
from _sealed_capsule import seal_home, sealed_capsule
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from securesystemslib.dsse import Envelope
from securesystemslib.exceptions import VerificationError
from securesystemslib.signer import SSlibKey  # type: ignore[attr-defined]


def _have_tools() -> bool:
    if not all(shutil.which(t) for t in ("unzip", "sha256sum", "jq", "openssl")):
        return False
    # LibreSSL has no `pkeyutl -rawin`, which Ed25519 needs.
    return subprocess.run(["openssl", "version"], capture_output=True).stdout.startswith(
        b"OpenSSL 3"
    )


pytestmark = pytest.mark.skipif(
    not _have_tools(), reason="needs unzip, sha256sum, jq and OpenSSL 3"
)

_PREDICATE = "https://novafabric.io/"
_MEMBERS_ENVELOPE = "attestations/bundle.intoto.json"
_MEMBERS_FILES = (_MEMBERS_ENVELOPE, "signatures/bundle.sig", "signatures/bundle.cert")
STOCK = frozenset({"archive", "artifact-digests", "signatures", "dsse-library"})


# -- stock tool wrappers -----------------------------------------------------------


def _run(*argv: str, stdin: bytes = b"", cwd: Path | None = None) -> bytes:
    return subprocess.run(argv, input=stdin, cwd=cwd, capture_output=True, check=True).stdout


def _sha256(data: bytes) -> str:
    return _run("sha256sum", stdin=data).split()[0].decode()


def _jq(program: str, data: bytes) -> bytes:
    # -a escapes non-ASCII as \uXXXX, as the recipe's step 1 says.
    return _run("jq", "-acSj", program, stdin=data)


def _spki_sha256(public_pem: bytes) -> str:
    return _sha256(_run("openssl", "pkey", "-pubin", "-outform", "DER", stdin=public_pem))


def _pae(payload_type: str, payload: bytes) -> bytes:
    kind = payload_type.encode()
    return b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)


def _openssl_verifies(work: Path, public_pem: bytes, message: bytes, sig: bytes) -> bool:
    (work / "key.pem").write_bytes(public_pem)
    (work / "message").write_bytes(message)
    (work / "signature").write_bytes(sig)
    done = subprocess.run(
        ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", "key.pem",
         "-rawin", "-in", "message", "-sigfile", "signature"],
        cwd=work,
        capture_output=True,
    )
    return done.returncode == 0


def _library_verifies(envelope: dict[str, object], public_pem: bytes) -> bool:
    parsed = Envelope.from_dict(json.loads(json.dumps(envelope)))  # from_dict consumes it
    public_key = serialization.load_pem_public_key(public_pem)
    keyid = next(iter(parsed.signatures))
    try:
        parsed.verify([SSlibKey.from_crypto(public_key, keyid=keyid)], 1)
    except VerificationError:
        return False
    return True


# -- format knowledge: not something a stock tool can supply ------------------------


def _capsule_root(root: Path) -> str:
    """README step 5. No stock tool builds this tree."""
    leaves = []
    for path in sorted((p for p in root.rglob("*") if p.is_file()),
                       key=lambda p: p.relative_to(root).parts):
        name = path.relative_to(root).as_posix().encode()
        content = hashlib.sha256(path.read_bytes()).digest()
        leaves.append(hashlib.sha256(
            b"\x02" + len(name).to_bytes(4, "big") + name + content).digest())

    def node(level: list[bytes]) -> bytes:
        if len(level) == 1:
            return level[0]
        split = 1
        while split * 2 < len(level):
            split *= 2
        return hashlib.sha256(b"\x01" + node(level[:split]) + node(level[split:])).digest()

    return node(leaves).hex()


@dataclass
class Result:
    failed: set[str] = field(default_factory=set)
    integrity: str = "VALID"  # VALID | INVALID | UNREADABLE
    trust: str = "UNANCHORED"  # UNANCHORED | PINNED | UNTRUSTED


def verify(bundle: Path, work: Path, pin: str | None = None) -> Result:
    """*pin* is the SHA-256 of the signer's SPKI DER, obtained outside the bundle."""
    result = Result()
    tree = work / "tree"
    tree.mkdir(parents=True)
    try:
        names = [n for n in _run("unzip", "-Z1", str(bundle)).decode().splitlines()
                 if not n.endswith("/")]
        # -n keeps the first of two same-named entries instead of prompting.
        _run("unzip", "-qq", "-n", str(bundle), "-d", str(tree))
    except subprocess.CalledProcessError:
        result.integrity = "UNREADABLE"
        return result

    def check(name: str, ok: bool) -> None:
        if not ok:
            result.failed.add(name)

    try:
        _checks(tree, work, names, pin, result, check)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError):
        # A file the recipe needs is missing or does not parse: never VALID.
        result.failed.add("structure")
    if result.failed:
        result.integrity = "INVALID"
    return result


def _checks(
    tree: Path,
    work: Path,
    names: list[str],
    pin: str | None,
    result: Result,
    check: Callable[[str, bool], None],
) -> None:
    raw = (tree / "manifest.json").read_bytes()
    manifest = json.loads(raw)

    check("archive", len(names) == len(set(names)))

    # STOCK: sha256sum --check over the manifest's own list.
    listing = "".join(
        f"{a['sha256'].removeprefix('sha256:')}  {a['path']}\n" for a in manifest["artifacts"]
    )
    done = subprocess.run(["sha256sum", "--check", "--strict", "--quiet", "-"],
                          input=listing.encode(), cwd=tree, capture_output=True)
    check("artifact-digests", done.returncode == 0)

    # STOCK: every envelope, with openssl and with securesystemslib.
    statements: dict[str, dict[str, Any]] = {}
    signers: set[str] = set()
    signatures = {s["envelope_path"]: s for s in manifest["signatures"]}
    for attestation in manifest["attestations"]:
        path = attestation["path"]
        entry = signatures[path]
        envelope = json.loads((tree / path).read_bytes())
        payload = base64.b64decode(envelope["payload"])
        public_pem = (tree / entry["certificate_path"]).read_bytes()
        sig = (tree / entry["signature_path"]).read_bytes()
        check("signatures", sig == base64.b64decode(envelope["signatures"][0]["sig"])
              and _openssl_verifies(work, public_pem,
                                    _pae(envelope["payloadType"], payload), sig))
        check("dsse-library", _library_verifies(envelope, public_pem))
        statements[path] = json.loads(payload)
        signers.add(_spki_sha256(public_pem))

    # EVERY certificate must be the pinned one: an attacker can re-sign a single
    # statement with their own key and leave the others alone.
    if pin is not None:
        result.trust = "PINNED" if signers == {pin} else "UNTRUSTED"
    check("one-signer", len(signers) == 1)

    # RECIPE from here on.
    check("manifest-hash", manifest["manifest_hash"]
          == "sha256:" + _sha256(_jq("del(.manifest_hash)", raw)))
    present = {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()}
    listed = {a["path"] for a in manifest["artifacts"]}
    check("no-unlisted-file", present == listed | {"manifest.json"})

    root = _capsule_root(tree / "run-capsule")
    seen: set[str] = set()
    for attestation in manifest["attestations"]:
        statement = statements[attestation["path"]]
        kind = statement["predicateType"].removeprefix(_PREDICATE)
        seen.add(kind)
        members = statement["predicate"].get("members")
        if kind == "runcapsule/v0":
            want = root
            check("capsule-root", statement["predicate"]["capsule_hash"]
                  == manifest["subject"]["capsule_hash"] == "sha256:" + root)
        elif kind == "redaction-proof/v0":
            proof = (tree / "run-capsule/redaction-proof.json").read_bytes()
            want = _jq(".chain_hash", proof).decode().strip('"').removeprefix("sha256:")
        elif kind == "lineage/v0":
            want = _sha256((tree / "lineage-subgraph/edges.jsonl").read_bytes())
        elif kind == "energy-receipts/v0":
            want = _sha256((tree / "run-capsule/energy-receipts.jsonl").read_bytes())
        elif kind == "evidence-bundle-members/v0":
            want = _sha256(_jq(".", json.dumps(members).encode()))
        else:
            check("known-predicate", False)
            continue
        digests = [s["digest"]["sha256"] for s in statement["subject"]]
        check("subjects", digests == [want]
              and attestation["subject_hashes"] in ([want], ["sha256:" + want]))
    # README step 4: derived/ holds exactly what the run statement says it carries.
    carried = {
        item["bundle_path"]: item["sha256"].removeprefix("sha256:")
        for statement in statements.values()
        for item in statement["predicate"].get("not_covered_by_seal", [])
        if "bundle_path" in item
    }
    check("carried", carried == {
        name: _sha256((tree / name).read_bytes())
        for name in present if name.startswith("derived/")
    })
    check("required-statements",{"runcapsule/v0", "lineage/v0",
                                  "evidence-bundle-members/v0"} <= seen)

    predicate = statements[_MEMBERS_ENVELOPE]["predicate"]
    check("members", predicate["members"] == {
        name: "sha256:" + _sha256((tree / name).read_bytes())
        for name in present - {"manifest.json", *_MEMBERS_FILES}
    })
    own = json.dumps(list(_MEMBERS_FILES))
    core = _jq(
        f"""{own} as $own | del(.manifest_hash)
        | .artifacts |= map(select(.path | IN($own[]) | not))
        | .attestations |= map(select(.path | IN($own[]) | not))
        | .signatures |= map(select(.envelope_path | IN($own[]) | not))""", raw)
    check("manifest-core", predicate["manifest_core_sha256"] == "sha256:" + _sha256(core))


# -- the bundle and its mutations ---------------------------------------------------


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    """One synthetic, model-free bundle and the signer pin taken from the key file."""
    from novafabric.capture.orchestrator import CaptureOrchestrator
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    base = tmp_path_factory.mktemp("independent")
    capsule = CaptureOrchestrator(base_dir=base / "runs").run(
        command=[sys.executable, "-c", "print('synthetic model-free run')"]
    ).capsule_dir
    private, public = generate_keypair(base / "keys")
    out = base / "bundle.zip"
    EvidenceBundleBuilder(capsule, LocalSigner(private), out).build()
    return out, _spki_sha256(public.read_bytes())


Files = dict[str, bytes]


def _read(bundle: Path) -> Files:
    with zipfile.ZipFile(bundle) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _write(out: Path, files: Files) -> Path:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return out


def _flip(files: Files, name: str) -> None:
    files[name] = bytes([files[name][0] ^ 1]) + files[name][1:]


def _edit_manifest(files: Files, *, rehash: bool, run_id: str | None = None,
                   redigest: str | None = None) -> None:
    manifest = json.loads(files["manifest.json"])
    if run_id is not None:
        manifest["subject"]["run_id"] = run_id
    for artifact in manifest["artifacts"]:
        if redigest is not None and artifact["path"] == redigest:
            artifact["sha256"] = "sha256:" + hashlib.sha256(files[redigest]).hexdigest()
    if rehash:
        del manifest["manifest_hash"]
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        manifest["manifest_hash"] = "sha256:" + hashlib.sha256(canonical).hexdigest()
    files["manifest.json"] = json.dumps(manifest, indent=2).encode()


def _other_public_key(work: Path) -> bytes:
    _run("openssl", "genpkey", "-algorithm", "ed25519", "-out", "other.key", cwd=work)
    return _run("openssl", "pkey", "-in", "other.key", "-pubout", cwd=work)


def _mutate(case: str, files: Files, work: Path) -> None:
    member = "run-capsule/trace.jsonl"
    if case == "member-edited":
        _flip(files, member)
    elif case == "member-deleted":
        del files["run-capsule/env.lock"]
    elif case == "file-added":
        files["run-capsule/extra.txt"] = b"unlisted"
    elif case in ("signature-flipped", "signature-flipped-rehashed"):
        _flip(files, "signatures/run.sig")
        if case.endswith("rehashed"):
            _edit_manifest(files, rehash=True, redigest="signatures/run.sig")
    elif case in ("key-swapped", "key-swapped-rehashed"):
        files["signatures/run.cert"] = _other_public_key(work)
        if case.endswith("rehashed"):
            _edit_manifest(files, rehash=True, redigest="signatures/run.cert")
    elif case == "manifest-edited":
        _edit_manifest(files, rehash=False, run_id="FORGED")
    elif case == "manifest-edited-rehashed":
        _edit_manifest(files, rehash=True, run_id="FORGED")
    elif case == "member-edited-rehashed":
        _flip(files, member)
        _edit_manifest(files, rehash=True, redigest=member)
    elif case == "statement-stripped":
        del files["signatures/run.sig"]
        del files["attestations/run.intoto.json"]
    elif case == "lineage-replaced":
        files["lineage-subgraph/edges.jsonl"] = b'{"forged":1}\n'
        _edit_manifest(files, rehash=True, redigest="lineage-subgraph/edges.jsonl")


def test_the_intact_bundle_verifies_against_an_external_pin(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    bundle, pin = produced
    assert verify(bundle, tmp_path, pin) == Result(set(), "VALID", "PINNED")


def test_without_a_pin_the_signer_is_unanchored(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    assert verify(produced[0], tmp_path) == Result(set(), "VALID", "UNANCHORED")


def test_a_wrong_pin_is_untrusted_not_invalid(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    assert verify(produced[0], tmp_path, "0" * 64) == Result(set(), "VALID", "UNTRUSTED")


@pytest.mark.parametrize("case", [
    "member-edited", "member-deleted", "file-added", "signature-flipped",
    "signature-flipped-rehashed", "key-swapped", "key-swapped-rehashed",
    "manifest-edited", "manifest-edited-rehashed", "member-edited-rehashed",
    "statement-stripped", "lineage-replaced",
])
def test_a_tampered_bundle_is_never_valid(
    case: str, produced: tuple[Path, str], tmp_path: Path
) -> None:
    bundle, pin = produced
    files = _read(bundle)
    _mutate(case, files, tmp_path)
    assert verify(_write(tmp_path / "bad.zip", files), tmp_path, pin).integrity == "INVALID"


def test_a_duplicate_entry_is_invalid(produced: tuple[Path, str], tmp_path: Path) -> None:
    bad = Path(shutil.copy(produced[0], tmp_path / "dup.zip"))
    with zipfile.ZipFile(bad, "a") as zf, warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate we want
        zf.writestr("run-capsule/trace.jsonl", b"second reading")
    assert "archive" in verify(bad, tmp_path, produced[1]).failed


def test_a_truncated_archive_is_unreadable(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    data = produced[0].read_bytes()
    bad = tmp_path / "cut.zip"
    bad.write_bytes(data[: len(data) // 2])
    assert verify(bad, tmp_path, produced[1]).integrity == "UNREADABLE"


@pytest.mark.parametrize("case", ["file-added", "manifest-edited-rehashed"])
def test_stock_checks_alone_do_not_detect(
    case: str, produced: tuple[Path, str], tmp_path: Path
) -> None:
    """The limit of the claim: these pass every stock check; only the recipe sees them."""
    bundle, pin = produced
    files = _read(bundle)
    _mutate(case, files, tmp_path)
    result = verify(_write(tmp_path / "bad.zip", files), tmp_path, pin)
    assert result.failed and not result.failed & STOCK


def _re_sign(files: Files, name: str, public: bytes, work: Path) -> None:
    """Re-sign statement *name* with ``other.key``, keeping the manifest consistent."""
    path = f"attestations/{name}.intoto.json"
    envelope = json.loads(files[path])
    (work / "pae").write_bytes(
        _pae(envelope["payloadType"], base64.b64decode(envelope["payload"])))
    _run("openssl", "pkeyutl", "-sign", "-inkey", "other.key", "-rawin", "-in", "pae",
         "-out", "new.sig", cwd=work)
    sig = (work / "new.sig").read_bytes()
    envelope["signatures"][0]["sig"] = base64.b64encode(sig).decode()
    files[path] = json.dumps(envelope).encode()
    files[f"signatures/{name}.sig"] = sig
    files[f"signatures/{name}.cert"] = public

    manifest = json.loads(files["manifest.json"])
    for artifact in manifest["artifacts"]:
        data = files[artifact["path"]]
        artifact["sha256"] = "sha256:" + hashlib.sha256(data).hexdigest()
        artifact["size_bytes"] = len(data)
    for attestation in manifest["attestations"]:
        if attestation["path"] == _MEMBERS_ENVELOPE:  # the others are signed: leave them
            attestation["sha256"] = "sha256:" + hashlib.sha256(files[_MEMBERS_ENVELOPE]).hexdigest()
    files["manifest.json"] = json.dumps(manifest).encode()
    _edit_manifest(files, rehash=True)


@pytest.mark.parametrize("name", ["run", "redaction", "lineage", "bundle"])
def test_a_statement_re_signed_with_another_key_is_untrusted(
    name: str, produced: tuple[Path, str], tmp_path: Path
) -> None:
    """Every signature verifies; only comparing every certificate to the pin fails."""
    bundle, pin = produced
    files = _read(bundle)
    _re_sign(files, name, _other_public_key(tmp_path), tmp_path)

    result = verify(_write(tmp_path / "bad.zip", files), tmp_path, pin)
    assert result.trust == "UNTRUSTED"
    assert not result.failed & {"signatures", "dsse-library"}
    assert "one-signer" in result.failed


def test_a_consistent_forgery_that_keeps_the_run_signature_is_not_pinned(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    """Pinning only ``run.cert`` accepts this: the run statement is untouched, and the
    attacker's members statement vouches for the altered lineage re-signature."""
    from novafabric.evidence.bundle import (
        MEMBERS_STATEMENT_FILES,
        sign_members_statement,
    )
    from novafabric.evidence.signing import LocalSigner

    bundle, pin = produced
    files = _read(bundle)
    _re_sign(files, "lineage", _other_public_key(tmp_path), tmp_path)
    manifest = json.loads(files.pop("manifest.json"))
    for member in MEMBERS_STATEMENT_FILES:
        del files[member]
    files.update(sign_members_statement(
        manifest,
        {n: "sha256:" + hashlib.sha256(b).hexdigest() for n, b in files.items()},
        LocalSigner(tmp_path / "other.key"),
    ))
    files["manifest.json"] = json.dumps(manifest).encode()

    result = verify(_write(tmp_path / "bad.zip", files), tmp_path, pin)
    assert result == Result({"one-signer"}, "INVALID", "UNTRUSTED")


def test_the_recipe_canonical_json_escapes_non_ascii() -> None:
    from novafabric.evidence.bundle import _canonical_manifest_hash

    value = {"note": "caf\u00e9 \U0001f600 \x7f"}
    escaped = _jq(".", json.dumps(value, ensure_ascii=False).encode())
    assert _canonical_manifest_hash(value) == "sha256:" + _sha256(escaped)
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert _canonical_manifest_hash(value) != "sha256:" + _sha256(raw.encode())


# -- a bundle that carries a file the seal does not cover ----------------------------

_CARRIED = "derived/c2pa-manifest.json"


@pytest.fixture
def carrying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    """A sealed capsule, one file added after sealing, exported with it carried."""
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    seal_home(tmp_path / "home", monkeypatch)
    capsule = sealed_capsule(tmp_path / "run")
    (capsule / "c2pa-manifest.json").write_text('{"a": 1}', encoding="utf-8")
    private, public = generate_keypair(tmp_path / "keys")
    out = tmp_path / "carried.zip"
    EvidenceBundleBuilder(capsule, LocalSigner(private), out, include_derived=True).build()
    return out, _spki_sha256(public.read_bytes())


def test_a_bundle_carrying_a_derived_file_verifies(
    carrying: tuple[Path, str], tmp_path: Path
) -> None:
    bundle, pin = carrying
    assert _read(bundle)[_CARRIED] == b'{"a": 1}'
    assert verify(bundle, tmp_path / "work", pin) == Result(set(), "VALID", "PINNED")


@pytest.mark.parametrize("rehash", [False, True])
def test_an_altered_derived_file_is_invalid(
    rehash: bool, carrying: tuple[Path, str], tmp_path: Path
) -> None:
    bundle, pin = carrying
    files = _read(bundle)
    files[_CARRIED] = b'{"a": 2}'
    if rehash:  # the unsigned manifest is made to agree; the two signed digests still do not
        _edit_manifest(files, rehash=True, redigest=_CARRIED)

    result = verify(_write(tmp_path / "bad.zip", files), tmp_path / "work", pin)

    assert result.integrity == "INVALID"
    assert {"carried", "members"} <= result.failed
    assert ("artifact-digests" in result.failed) is not rehash


# -- the commands printed in docs/verify-a-bundle-with-stock-tools.md ------------------

_PAGE = Path(__file__).parents[2] / "docs" / "verify-a-bundle-with-stock-tools.md"
_PASS, _FAIL, _UNKNOWN, _UNTRUSTED = 0, 1, 2, 3


def _follow_the_page(bundle: Path, work: Path, signer: bytes) -> int:
    """Run the page's two scripts as printed; its exit code is the first that is not 0."""
    return _page_run(bundle, work, signer)[0]


def _page_run(bundle: Path, work: Path, signer: bytes, **anchors: str) -> tuple[int, str]:
    """As :func:`_follow_the_page`, with ``SEAL_CA``/``TSA_CA`` and what the scripts printed."""
    env = {k: v for k, v in os.environ.items() if k not in ("SEAL_CA", "TSA_CA")} | anchors
    printed = ""
    page = _PAGE.read_text(encoding="utf-8")
    here = work / "reader"
    here.mkdir(parents=True)
    (here / "signer.pub.pem").write_bytes(signer)
    for name, pattern in (("check_layout.py", r"```python\n(.*?)```"),
                          ("check_signatures.sh", r"```bash\n(#!.*?)```")):
        block = re.search(pattern, page, re.DOTALL)
        assert block is not None, f"the page no longer prints {name}"
        (here / name).write_text(block[1], encoding="utf-8")
    for argv in ([sys.executable, "-I", "check_layout.py", str(bundle), "checked"],
                 ["bash", "check_signatures.sh", "checked", "signer.pub.pem"]):
        done = subprocess.run(
            argv, cwd=here, env=env, capture_output=True, text=True, check=False
        )
        printed += done.stdout
        if done.returncode:
            return done.returncode, printed
    return _PASS, printed


@pytest.mark.parametrize(("case", "expected"), [
    ("intact", _PASS), ("member-edited", _FAIL), ("member-deleted", _FAIL),
    ("file-added", _FAIL), ("signature-flipped-rehashed", _FAIL),
    ("key-swapped-rehashed", _FAIL), ("manifest-edited-rehashed", _FAIL),
    ("member-edited-rehashed", _FAIL), ("statement-stripped", _FAIL),
])
def test_the_page_commands_judge_a_bundle(
    case: str, expected: int, produced: tuple[Path, str], tmp_path: Path
) -> None:
    files = _read(produced[0])
    signer = files["signatures/run.cert"]
    _mutate(case, files, tmp_path)
    assert _follow_the_page(_write(tmp_path / "b.zip", files), tmp_path, signer) == expected


def test_the_page_commands_refuse_a_foreign_signer(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    other = _other_public_key(tmp_path)
    assert _follow_the_page(produced[0], tmp_path, other) == _UNTRUSTED


def test_the_page_commands_compare_the_members_statement_key(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    """Nothing signs this statement's own entry, so only the key comparison sees it."""
    files = _read(produced[0])
    signer = files["signatures/run.cert"]
    _re_sign(files, "bundle", _other_public_key(tmp_path), tmp_path)
    assert _follow_the_page(
        _write(tmp_path / "b.zip", files), tmp_path, signer) == _UNTRUSTED


def test_the_page_commands_do_not_pass_an_unknown_schema(
    produced: tuple[Path, str], tmp_path: Path
) -> None:
    files = _read(produced[0])
    manifest = json.loads(files["manifest.json"])
    manifest["schema_version"] = "9.0.0"
    files["manifest.json"] = json.dumps(manifest).encode()
    _edit_manifest(files, rehash=True)
    assert _follow_the_page(
        _write(tmp_path / "b.zip", files), tmp_path, files["signatures/run.cert"]) == _UNKNOWN


@pytest.mark.parametrize(("field", "expected"), [
    ("signer_identity", _FAIL), ("issuer", _FAIL), ("signed_at", _PASS)])
def test_the_page_judges_the_entry_nothing_signs(
    field: str, expected: int, produced: tuple[Path, str], tmp_path: Path
) -> None:
    """``signed_at`` is a limit of the format that the page names."""
    files = _read(produced[0])
    manifest = json.loads(files["manifest.json"])
    (entry,) = (s for s in manifest["signatures"] if s["envelope_path"] == _MEMBERS_ENVELOPE)
    entry[field] = "2001-01-01T00:00:00Z"
    files["manifest.json"] = json.dumps(manifest).encode()
    _edit_manifest(files, rehash=True)
    assert _follow_the_page(
        _write(tmp_path / "b.zip", files), tmp_path, files["signatures/run.cert"]) == expected
    assert "replaced by another time | not found | **not found** |" in (
        _PAGE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", ["artifacts", "attestations", "signatures"])
def test_the_page_refuses_a_remark_in_an_unsigned_entry(
    key: str, produced: tuple[Path, str], tmp_path: Path
) -> None:
    files = _read(produced[0])
    manifest = json.loads(files["manifest.json"])
    path = "envelope_path" if key == "signatures" else "path"
    (entry,) = (e for e in manifest[key] if e[path] == _MEMBERS_ENVELOPE)
    entry["verified_by"] = "An Authority"
    files["manifest.json"] = json.dumps(manifest).encode()
    _edit_manifest(files, rehash=True)
    assert _follow_the_page(
        _write(tmp_path / "b.zip", files), tmp_path, files["signatures/run.cert"]) == _FAIL


def test_the_page_commands_accept_a_carried_derived_file(
    carrying: tuple[Path, str], tmp_path: Path
) -> None:
    signer = _read(carrying[0])["signatures/run.cert"]
    assert _follow_the_page(carrying[0], tmp_path, signer) == _PASS


# -- golden bundles: written by released wheels (scripts/gen_golden_bundle.sh) --------

_FIXTURES = Path(__file__).parents[1] / "fixtures"
_GOLDEN = _FIXTURES / "golden-bundle" / "v0.122.0"
_OLDER = _FIXTURES / "golden-bundle" / "v0.106.0"
_SEAL_TRUST = _FIXTURES / "golden-capsule" / "v0.109.0-evidence-lab" / "trust"


def _golden(out: Path, fixture: Path = _GOLDEN, **anchors: str) -> tuple[int, str]:
    signer = (fixture / "signer.pub").read_bytes()
    return _page_run(fixture / "bundle.zip", out, signer, **anchors)


def test_a_dsse_library_verifies_the_seal_envelope_under_an_outside_ca() -> None:
    """The capsule seal (ECDSA P-256) of a released bundle, checked by securesystemslib.

    Its key counts only because the CA kept outside the bundle issued its certificate.
    """
    with zipfile.ZipFile(_GOLDEN / "bundle.zip") as archive:
        sealed = json.loads(archive.read("run-capsule/.seal/manifest.dsse"))
    ca = x509.load_pem_x509_certificate((_SEAL_TRUST / "local-seal-ca.crt").read_bytes())
    signature = sealed["signatures"][0]
    cert = x509.load_der_x509_certificate(base64.b64decode(signature["cert"]))
    cert.verify_directly_issued_by(ca)
    key = SSlibKey.from_crypto(cert.public_key())
    envelope = {**sealed, "signatures": [{**signature, "keyid": key.keyid}]}

    def verify(document: dict[str, Any]) -> None:
        # from_dict takes the signatures apart, so each check gets its own copy.
        Envelope.from_dict(copy.deepcopy(document)).verify([key], 1)

    verify(envelope)

    body = bytearray(base64.b64decode(sealed["payload"]))
    body[len(body) // 2] ^= 1
    changes: tuple[dict[str, Any], ...] = (
        {"payload": base64.b64encode(bytes(body)).decode()},
        {"payloadType": "text/plain"},
        {"signatures": []},
    )
    for change in changes:
        with pytest.raises(VerificationError):
            verify({**envelope, **change})


@pytest.mark.parametrize("fixture", [_GOLDEN, _OLDER], ids=lambda p: p.name)
def test_a_golden_bundle_is_the_released_bytes(fixture: Path) -> None:
    """A golden bundle is never rewritten to make a test pass."""
    record = json.loads((fixture / "MANIFEST.json").read_text(encoding="utf-8"))
    assert record["novafabric_version"] == fixture.name.removeprefix("v")
    assert record["bundle_sha256"] == _sha256((fixture / "bundle.zip").read_bytes())


def test_the_golden_bundle_passes_and_names_what_was_not_checked(tmp_path: Path) -> None:
    code, printed = _golden(tmp_path)
    assert code == _PASS
    assert "NOT CHECKED: who holds its key (set SEAL_CA)" in printed
    assert "NOT CHECKED: the timestamp token over run.intoto.json (set TSA_CA)" in printed
    for unchecked in ("capsule.yaml against the sealed manifest", "log proof", "custody events"):
        assert unchecked in printed
    # The page shows exactly what a pass prints.
    page = _PAGE.read_text(encoding="utf-8")
    for line in printed.splitlines():
        assert line in page, line


def test_the_golden_bundle_passes_with_both_outside_certificates(tmp_path: Path) -> None:
    code, printed = _golden(
        tmp_path,
        SEAL_CA=str(_SEAL_TRUST / "local-seal-ca.crt"),
        TSA_CA=str(_GOLDEN / "tsa-ca.cer"),
    )
    assert code == _PASS
    assert "certificate issued under SEAL_CA" in printed
    assert "timestamp over run.intoto.json: OK under TSA_CA" in printed


@pytest.mark.parametrize(("name", "ca", "code", "says"), [
    ("SEAL_CA", _SEAL_TRUST / "other-local-ca.crt", _UNTRUSTED, "does not verify under SEAL_CA"),
    ("TSA_CA", _SEAL_TRUST / "local-seal-ca.crt", _FAIL, "does not verify under TSA_CA"),
])
def test_the_golden_bundle_is_refused_under_a_wrong_certificate(
    name: str, ca: Path, code: int, says: str, tmp_path: Path
) -> None:
    got, printed = _golden(tmp_path, **{name: str(ca)})
    assert (got, says in printed) == (code, True)


def test_a_golden_bundle_of_an_older_release_is_not_passed(tmp_path: Path) -> None:
    code, printed = _golden(tmp_path, _OLDER)
    assert (code, "older bundle" in printed) == (_UNKNOWN, True)


def test_no_file_of_the_golden_bundle_can_be_changed_or_removed(tmp_path: Path) -> None:
    files = _read(_GOLDEN / "bundle.zip")
    signer = (_GOLDEN / "signer.pub").read_bytes()
    passed = []
    for index, name in enumerate(files):
        changed = dict(files)
        changed[name] = files[name][:-1] + bytes([files[name][-1] ^ 1]) if files[name] else b"x"
        removed = {n: b for n, b in files.items() if n != name}
        for kind, altered in (("changed", changed), ("removed", removed)):
            work = tmp_path / f"{index}-{kind}"
            work.mkdir()
            bad = _write(work / "bad.zip", altered)
            if _follow_the_page(bad, work, signer) == _PASS:
                passed.append(f"{kind} {name}")
    assert passed == []


@pytest.mark.parametrize("name", ["SEAL_CA", "TSA_CA"])
def test_a_certificate_with_nothing_to_check_is_not_a_pass(
    name: str, produced: tuple[Path, str], tmp_path: Path
) -> None:
    """The unsealed, untimestamped bundle: what was asked for cannot be answered."""
    signer = _read(produced[0])["signatures/run.cert"]
    code, _ = _page_run(
        produced[0], tmp_path, signer, **{name: str(_GOLDEN / "tsa-ca.cer")}
    )
    assert code == _UNKNOWN


# -- what only the holder of the signer's key could alter -----------------------------


def _build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, alter: Callable[[Path], None],
    *, custody: bool = False,
) -> tuple[Path, Any]:
    """A bundle of a released, sealed capsule that *alter* changed first, signed by a fresh key.

    The export's own seal checks are switched off: this is a signer who exports what
    ``nova`` would refuse.
    """
    from novafabric.compliance.export import _seal_guard
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner, generate_keypair
    from novafabric.trust.novaseal import capsule_verify

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    capsule = materialise(_SEAL_TRUST.parent, tmp_path / "golden") / "corrected"
    alter(capsule)
    sealed = (capsule / ".seal").is_dir()
    monkeypatch.setattr(_seal_guard, "seal_is_valid_or_refuse", lambda *a, **k: sealed)
    monkeypatch.setattr(_seal_guard, "files_outside_seal", lambda *a, **k: ())
    monkeypatch.setattr(capsule_verify, "redaction_proof_not_covered", lambda *a, **k: False)
    private, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(private)
    out = tmp_path / "bundle.zip"
    EvidenceBundleBuilder(capsule, signer, out, with_custody=custody).build()
    return out, signer


def _openssl_sign(work: Path, key: str, message: bytes, *digest: str) -> bytes:
    (work / "to-sign").write_bytes(message)
    argv = (("dgst", "-sha256", "-sign", key, "-out", "made.sig", "to-sign") if digest else
            ("pkeyutl", "-sign", "-inkey", key, "-rawin", "-in", "to-sign", "-out", "made.sig"))
    _run("openssl", *argv, cwd=work)
    return (work / "made.sig").read_bytes()


def _edit_envelope(capsule: Path, **entry: str) -> None:
    path = capsule / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_bytes())
    envelope["signatures"][0].update(entry)
    path.write_text(json.dumps(envelope), encoding="utf-8")


def _break_seal_signature(capsule: Path) -> None:
    envelope = json.loads((capsule / ".seal" / "manifest.dsse").read_bytes())
    sig = base64.b64decode(envelope["signatures"][0]["sig"])
    _edit_envelope(capsule, sig=base64.b64encode(sig[:-1] + bytes([sig[-1] ^ 1])).decode())


def _change_sealed_file(capsule: Path) -> None:
    with (capsule / "trace.jsonl").open("ab") as handle:
        handle.write(b"\n")


def _change_unsealed_scan_record(capsule: Path) -> None:
    shutil.rmtree(capsule / ".seal")
    path = capsule / "redaction-proof.json"
    proof = json.loads(path.read_bytes())
    proof["added_later"] = True
    path.write_text(json.dumps(proof), encoding="utf-8")


@pytest.mark.parametrize(("alter", "says"), [
    (_change_sealed_file, "sealed file 'trace.jsonl'"),
    (_break_seal_signature, "signature of the capsule's seal does not verify"),
    (lambda capsule: _edit_envelope(capsule, keyid="0" * 64), "keyid of the seal"),
], ids=["sealed-file", "seal-signature", "seal-keyid"])
def test_the_page_checks_the_capsule_behind_the_exporters_signature(
    alter: Callable[[Path], None], says: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, signer = _build(tmp_path, monkeypatch, alter)
    code, printed = _page_run(bundle, tmp_path / "work", signer.public_pem)
    assert (code, says in printed) == (_FAIL, True), printed


def test_the_page_reports_a_scan_record_that_disagrees_with_its_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note, not a failure: earlier versions of ``nova migrate`` left the old hash."""
    bundle, signer = _build(tmp_path, monkeypatch, _change_unsealed_scan_record)
    code, printed = _page_run(bundle, tmp_path / "work", signer.public_pem)
    assert code == _PASS, printed
    assert "NOTE: redaction-proof.json does not match its own chain_hash" in printed
    assert "NOTE: the capsule carries no seal" in printed


@pytest.mark.parametrize(("kind", "old_encoding"), [("ed25519", False), ("ec", True)])
def test_the_page_reads_the_other_seal_forms(
    kind: str, old_encoding: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Ed25519 seal, and the pre-v0.103 bytes a seal was signed over."""
    def reseal(capsule: Path) -> None:
        algorithm = (("-newkey", "ed25519") if kind == "ed25519" else
                     ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"))
        _run("openssl", "req", "-x509", *algorithm, "-nodes", "-days", "2", "-subj",
             "/CN=test sealer", "-keyout", "sealer.key", "-out", "sealer.crt", cwd=tmp_path)
        der = _run("openssl", "x509", "-in", "sealer.crt", "-outform", "DER", cwd=tmp_path)
        envelope = json.loads((capsule / ".seal" / "manifest.dsse").read_bytes())
        payload = base64.b64decode(envelope["payload"])
        name = envelope["payloadType"].encode()
        message = (b"DSSEv1" + len(name).to_bytes(8, "little") + name
                   + len(payload).to_bytes(8, "little") + payload
                   if old_encoding else _pae(envelope["payloadType"], payload))
        sig = _openssl_sign(tmp_path, "sealer.key", message, *(["ec"] if kind == "ec" else []))
        _edit_envelope(capsule, sig=base64.b64encode(sig).decode(),
                       cert=base64.b64encode(der).decode(), keyid=_sha256(der))
        log = capsule / ".seal" / "log-entry.json"
        entry = json.loads(log.read_bytes())
        entry["entry"]["keyid"] = _sha256(der)
        log.write_text(json.dumps(entry), encoding="utf-8")

    bundle, signer = _build(tmp_path, monkeypatch, reseal)
    code, printed = _page_run(
        bundle, tmp_path / "work", signer.public_pem, SEAL_CA=str(tmp_path / "sealer.crt")
    )
    assert (code, "certificate issued under SEAL_CA" in printed) == (_PASS, True), printed


def test_the_page_checks_the_seals_own_timestamp_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token over ``.seal/manifest.dsse``, from a throwaway local authority."""
    for name in ("ca", "tsa"):
        _run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN=test {name}",
             "-keyout", f"{name}.key", "-out", f"{name}.csr", cwd=tmp_path)
    (tmp_path / "ca.ext").write_text("basicConstraints=critical,CA:TRUE\n")
    (tmp_path / "tsa.ext").write_text("extendedKeyUsage=critical,timeStamping\n")
    _run("openssl", "x509", "-req", "-in", "ca.csr", "-signkey", "ca.key", "-days", "2",
         "-extfile", "ca.ext", "-out", "ca.crt", cwd=tmp_path)
    _run("openssl", "x509", "-req", "-in", "tsa.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
         "-set_serial", "2", "-days", "2", "-extfile", "tsa.ext", "-out", "tsa.crt", cwd=tmp_path)
    (tmp_path / "tsa.cnf").write_text(
        "[tsa]\ndefault_tsa = t\n[t]\nserial = serial\nsigner_cert = tsa.crt\n"
        "signer_key = tsa.key\nsigner_digest = sha256\ndefault_policy = 1.2.3.4.1\n"
        "digests = sha256\ness_cert_id_alg = sha256\n")
    (tmp_path / "serial").write_text("01\n")

    def stamp(capsule: Path) -> None:
        envelope = str(capsule / ".seal" / "manifest.dsse")
        _run("openssl", "ts", "-query", "-data", envelope, "-sha256", "-cert",
             "-out", "seal.tsq", cwd=tmp_path)
        _run("openssl", "ts", "-reply", "-config", "tsa.cnf", "-queryfile", "seal.tsq",
             "-out", str(capsule / ".seal" / "manifest.dsse.tsr"), cwd=tmp_path)

    bundle, signer = _build(tmp_path, monkeypatch, stamp)
    code, printed = _page_run(
        bundle, tmp_path / "work", signer.public_pem, TSA_CA=str(tmp_path / "ca.crt")
    )
    assert (code, "timestamp over manifest.dsse: OK under TSA_CA" in printed) == (_PASS, True)


def _sign_again(bundle: Path, signer: Any, edit: Callable[[dict[str, Any]], None]) -> None:
    """Rewrite *bundle* with a manifest *edit* that the members statement then signs."""
    from novafabric.evidence.bundle import MEMBERS_STATEMENT_FILES, sign_members_statement

    files = _read(bundle)
    manifest = json.loads(files.pop("manifest.json"))
    for member in MEMBERS_STATEMENT_FILES:
        del files[member]
    for field_, key in (("artifacts", "path"), ("attestations", "path"),
                        ("signatures", "envelope_path")):
        manifest[field_] = [
            e for e in manifest[field_] if e[key] not in MEMBERS_STATEMENT_FILES
        ]
    edit(manifest)
    files.update(sign_members_statement(
        manifest,
        {n: "sha256:" + hashlib.sha256(b).hexdigest() for n, b in files.items()},
        signer,
    ))
    files["manifest.json"] = json.dumps(manifest).encode()
    _write(bundle, files)


def _set(*where: str | int, value: object) -> Callable[[dict[str, Any]], None]:
    def edit(manifest: dict[str, Any]) -> None:
        at: Any = manifest
        for step in where[:-1]:
            at = at[step]
        at[where[-1]] = value

    return edit


@pytest.mark.parametrize(("edit", "says"), [
    (_set("artifacts", 0, "size_bytes", value=1), "size of "),
    (_set("attestations", 0, "sha256", value="sha256:" + "0" * 64), "attestations[] entry"),
    (_set("attestations", 0, "subject_hashes", value=["0" * 64]), "attestations[] entry"),
    (_set("schemas", 0, "sha256", value="sha256:" + "0" * 64), "schemas[]"),
    (_set("manifest_dsse_tsr_sha256", value="sha256:" + "0" * 64), "manifest_dsse_tsr_sha256"),
], ids=["size", "attestation-digest", "subject-hash", "schema-digest", "token-digest"])
def test_the_page_checks_every_digest_the_manifest_states(
    edit: Callable[[dict[str, Any]], None], says: str, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signed, but false: only comparing the stated value with the file finds it."""
    bundle, signer = _build(tmp_path, monkeypatch, lambda capsule: None)
    _sign_again(bundle, signer, edit)
    code, printed = _page_run(bundle, tmp_path / "work", signer.public_pem)
    assert (code, says in printed) == (_FAIL, True), printed


@pytest.mark.parametrize(("forger", "code"), [(None, _PASS), ("broken", _FAIL),
                                              ("other-key", _UNTRUSTED)])
def test_the_page_checks_the_custody_signature(
    forger: str | None, code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, signer = _build(tmp_path, monkeypatch, lambda capsule: None, custody=True)

    def edit(manifest: dict[str, Any]) -> None:
        mark = manifest["self_authentication"]["certification"]["signature"]
        if forger == "broken":
            mark["signature_b64"] = base64.b64encode(bytes(64)).decode()
        elif forger == "other-key":
            mark["public_key_pem"] = _other_public_key(tmp_path).decode()
            acquired = manifest["chain_of_custody"]["acquisition"]["hash_at_acquisition"]
            sig = _openssl_sign(tmp_path, "other.key", acquired.encode())
            mark["signature_b64"] = base64.b64encode(sig).decode()

    _sign_again(bundle, signer, edit)
    assert _page_run(bundle, tmp_path / "work", signer.public_pem)[0] == code
