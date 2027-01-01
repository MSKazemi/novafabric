"""The offline browser verifier agrees with ``verify_bundle_archive`` and never over-claims.

``docs/browser-verifier/bundle-verifier.html`` is a port of the Python recipe. Its inline
script is run here in Node, over bundles built by the real builders from the golden capsules,
and compared with the Python verdict. Skipped when Node 22+ is not installed.

The last section feeds the page hostile archives (a member declaring more than the page will
hold, a lying size, overlapping or duplicate entries, damaged bytes, ZIP64, truncation) and
requires a verdict that is not PASSED, with the reason in ``problems``. Each test says in its
docstring whether it fails when the page's guard is removed (it catches that defect) or only
pins a result that a second guard also produces (a regression pin).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import warnings
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import _bundle_layout as one_reading
import _golden_capsule as gc
import pytest
import yaml
from _sealed_capsule import seal_home, sealed_capsule
from seal.test_verify_bundle_incomplete import _MARKER, _sealed_capture
from seal.test_verify_evidence_bundle import _files, _make_bundle

from evidence.test_bundle_repeated_keys import SEAL_CASES
from novafabric.compliance.export import _seal_guard
from novafabric.evidence import zip_layout
from novafabric.evidence.bundle import (
    MEMBERS_STATEMENT_FILES,
    CapsuleSetBundleBuilder,
    EvidenceBundleBuilder,
    _canonical_manifest_hash,
    sign_members_statement,
)
from novafabric.evidence.bundle_verify import BundleArchiveError, verify_bundle_archive
from novafabric.evidence.intoto import dsse_sign, dsse_sign_payload
from novafabric.evidence.signing import LocalSigner, generate_keypair

PAGE = Path(__file__).resolve().parents[2] / "docs" / "browser-verifier" / "bundle-verifier.html"

# argv: page, bundle, [public key]. Any network API throws.
HARNESS = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const source = /<script id="nf-verifier">([\s\S]*?)<\/script>/.exec(html)[1];
for (const name of ["fetch", "XMLHttpRequest", "WebSocket", "EventSource"]) {
  globalThis[name] = () => { throw new Error("network used"); };
}
if (process.env.NF_WITHOUT) {
  Object.defineProperty(globalThis, process.env.NF_WITHOUT, { value: undefined, configurable: true });
}
let digests = 0;
if (globalThis.crypto && globalThis.crypto.subtle) {
  const digest = globalThis.crypto.subtle.digest.bind(globalThis.crypto.subtle);
  globalThis.crypto.subtle.digest = (...args) => { digests++; return digest(...args); };
}
new Function(source)();
const key = process.argv[4] ? fs.readFileSync(process.argv[4], "utf8") : "";
globalThis.NovaBundleVerifier.verifyBundle(new Uint8Array(fs.readFileSync(process.argv[3])), key)
  .then((r) => process.stdout.write(JSON.stringify({ ...r, digests })));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    version = subprocess.run(
        [node, "--version"], capture_output=True, text=True, check=True, timeout=30
    ).stdout
    if int(version.lstrip("v").split(".")[0]) < 22:
        pytest.skip(f"node {version.strip()} is older than 22")
    return node


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("browser-verifier")
    golden = gc.materialise(gc.fixture_dirs()[0], root / "golden")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        private, public = generate_keypair(root / "keys")
        _, other_public = generate_keypair(root / "other-keys")
        signer = LocalSigner(private)
        unsafe, corrected = golden / "unsafe", golden / "corrected"
        bundles = {
            "unsafe": EvidenceBundleBuilder(unsafe, signer, root / "unsafe.zip").build(),
            "corrected": EvidenceBundleBuilder(corrected, signer, root / "corrected.zip").build(),
            "set": CapsuleSetBundleBuilder([unsafe, corrected], signer, root / "set.zip").build(),
            "curated": CapsuleSetBundleBuilder(
                [unsafe, corrected], signer, root / "curated.zip", curation={"items": []}
            ).build(),
        }
        for name, left_out in (("partial", ["run-left-1", "run-left-2"]), ("whole", [])):
            ids = [
                yaml.safe_load((c / "capsule.yaml").read_text())["run_id"]
                for c in (unsafe, corrected)
            ]
            bundles[name] = CapsuleSetBundleBuilder(
                [unsafe, corrected], signer, root / f"{name}.zip", population=[*ids, *left_out],
                exported_by="<b>A. Tester</b>" if name == "partial" else None,
            ).build()  # fmt: skip
        mp.setattr(EvidenceBundleBuilder, "_SIGN_MEMBERS", False)
        bundles["legacy"] = EvidenceBundleBuilder(corrected, signer, root / "legacy.zip").build()
    finally:
        mp.undo()
    (root / "harness.js").write_text(HARNESS)
    return {"root": root, "key": public, "other_key": other_public, "private": private, **bundles}


def _browser(
    built: dict[str, Any], bundle: Path, key: Path | None = None, without: str = ""
) -> dict[str, Any]:
    args = [_node(), str(built["root"] / "harness.js"), str(PAGE), str(bundle)]
    if key is not None:
        args.append(str(key))
    env = {**os.environ, "NF_WITHOUT": without}
    done = subprocess.run(
        args, capture_output=True, text=True, timeout=120, env=env, cwd=built["root"]
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def _python(bundle: Path, key: Path | None) -> tuple[str, str, list[str]]:
    pems = [key.read_bytes()] if key is not None else []
    with zipfile.ZipFile(bundle) as zf:
        outcome = verify_bundle_archive(zf, trusted_public_pems=pems)
    if not outcome.ok:
        verdict = "failed"
    else:
        verdict = "passed" if outcome.members_signed else "passed_signed_content_only"
    return verdict, outcome.signer_trust, outcome.unsigned_members


def _same(built: dict[str, Any], bundle: Path, key: Path | None) -> dict[str, Any]:
    result = _browser(built, bundle, key)
    verdict, trust, unsigned = _python(bundle, key)
    assert (result["verdict"], result["signerTrust"]) == (verdict, trust), result["problems"]
    assert sorted(result["unsignedMembers"]) == sorted(unsigned)
    with zipfile.ZipFile(bundle) as zf:
        outcome = verify_bundle_archive(
            zf, trusted_public_pems=[key.read_bytes()] if key is not None else []
        )
    left_out = outcome.selection.left_out_run_ids if outcome.selection is not None else []
    assert (result["scopeNote"], result["leftOut"]) == (outcome.scope_note, left_out)
    return result


Edit = Callable[[dict[str, bytes]], None]


def _rewrite(built: dict[str, Any], name: str, edit: Edit, source: str = "corrected") -> Path:
    with zipfile.ZipFile(built[source]) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    edit(members)
    out: Path = built["root"] / f"{name}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for member, data in members.items():
            zf.writestr(member, data)
    return out


def _refresh_manifest(members: dict[str, bytes]) -> None:
    """What a forger does: write the new digests back and recompute the self-hash."""
    manifest = json.loads(members["manifest.json"])
    for entry in manifest["artifacts"]:
        if entry["path"] in members:
            entry["sha256"] = "sha256:" + hashlib.sha256(members[entry["path"]]).hexdigest()
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    members["manifest.json"] = json.dumps(manifest).encode()


def _edit_capsule(members: dict[str, bytes]) -> None:
    members["run-capsule/model-calls.jsonl"] += b"{}\n"


def _forge_capsule(members: dict[str, bytes]) -> None:
    _edit_capsule(members)
    _refresh_manifest(members)


def _forge_readme(members: dict[str, bytes]) -> None:
    members["README.md"] = b"# Verified by someone important\n"
    _refresh_manifest(members)


def _add_file(members: dict[str, bytes]) -> None:
    members["extra.txt"] = b"x"


def _drop_file(members: dict[str, bytes]) -> None:
    del members["run-capsule/env.lock"]


def _strip_members_statement(members: dict[str, bytes]) -> None:
    gone = {"attestations/bundle.intoto.json", "signatures/bundle.sig", "signatures/bundle.cert"}
    for name in gone:
        del members[name]
    manifest = json.loads(members["manifest.json"])
    for key, field in (
        ("artifacts", "path"),
        ("attestations", "path"),
        ("signatures", "envelope_path"),
    ):
        manifest[key] = [e for e in manifest[key] if e[field] not in gone]
    members["manifest.json"] = json.dumps(manifest).encode()
    _refresh_manifest(members)


@pytest.mark.parametrize("name", ["unsafe", "corrected", "set", "legacy"])
@pytest.mark.parametrize("pinned", [True, False])
def test_golden_bundles_get_the_python_verdict(
    built: dict[str, Any], name: str, pinned: bool
) -> None:
    result = _same(built, built[name], built["key"] if pinned else None)
    assert result["verdict"] != "failed"
    assert result["signerTrust"] == ("anchored" if pinned else "unanchored")
    statuses = {c["name"]: c["status"] for c in result["checks"]}
    if not pinned:
        assert statuses["Signer is the trusted key you gave"] == "not_checked"
    if name == "legacy":
        assert result["verdict"] == "passed_signed_content_only"
        assert statuses["Every file is covered by the signed members statement"] == "not_checked"
    assert result["notChecked"]


@pytest.mark.parametrize("name", ["partial", "whole", "curated", "set"])
def test_the_page_says_what_a_selection_leaves_out(built: dict[str, Any], name: str) -> None:
    result = _same(built, built[name], built["key"])

    assert result["verdict"] == "passed"
    assert result["partial"] is (name == "partial")
    assert result["leftOut"] == (["run-left-1", "run-left-2"] if name == "partial" else [])
    note = {"partial": "holds 2 of the 4 runs", "whole": "holds all 2 runs", "curated": "Curated"}
    assert note[name] in result["scopeNote"] if name in note else result["scopeNote"] is None
    who = {"partial": "<b>A. Tester</b>", "whole": "not stated"}.get(name)
    assert result["stated"] == ([f"Exported by: {who}", "Authority: not stated"] if who else [])


def _resign(built: dict[str, Any], members: dict[str, bytes]) -> None:
    """The members statement again, by its own signer, over *members* as they now are."""
    _refresh_manifest(members)
    manifest = json.loads(members.pop("manifest.json"))
    covered = {
        n: "sha256:" + hashlib.sha256(d).hexdigest()
        for n, d in members.items()
        if n not in MEMBERS_STATEMENT_FILES
    }
    members.update(sign_members_statement(manifest, covered, LocalSigner(built["private"])))
    members["manifest.json"] = json.dumps(manifest).encode()


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"left_out_run_ids": ["run-left-1"]}, "do not match its lists"),
        ({"left_out_run_ids": ["run-left-1", "run-left-1"]}, "lists a run twice"),
        ({"held_run_ids": ["run-x", "run-y"]}, "are not the runs the bundle signs"),
        ({"note": "nothing is missing"}, "not a declaration this version reads"),
        (
            {"export_statement": {"exported_by": "A", "authority": "B", "basis": "checked"}},
            "not a declaration this version reads",
        ),
        (None, ""),
    ],
    ids=["count", "repeated", "other-runs", "unknown-field", "claims-a-check", "unsigned-edit"],
)
def test_a_wrong_declaration_fails_in_both(
    built: dict[str, Any], change: dict[str, Any] | None, why: str, request: Any
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        declared = json.loads(members["selection.json"])
        declared.update(change or {"left_out_run_ids": []})
        members["selection.json"] = json.dumps(declared).encode()
        if change is None:
            _refresh_manifest(members)
        else:
            _resign(built, members)

    name = "selection-" + str(request.node.callspec.id)
    result = _same(built, _rewrite(built, name, edit, source="partial"), built["key"])

    assert result["verdict"] == "failed"
    assert any(why in p for p in result["problems"]), result["problems"]


@pytest.mark.parametrize(
    "edit",
    [_edit_capsule, _forge_capsule, _forge_readme, _add_file, _drop_file, _strip_members_statement],
)
def test_tampered_bundles_fail_in_both(built: dict[str, Any], edit: Edit) -> None:
    bundle = _rewrite(built, edit.__name__, edit)
    assert _same(built, bundle, built["key"])["verdict"] == "failed"


def _own_entry(manifest: dict[str, Any]) -> dict[str, Any]:
    path = "attestations/bundle.intoto.json"
    (entry,) = (s for s in manifest["signatures"] if s["envelope_path"] == path)
    return entry  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("change", "verdict"),
    [
        ({"signer_identity": "An Authority"}, "failed"),
        ({"issuer": "An Authority"}, "failed"),
        ({"signature_algorithm": None}, "failed"),
        ({"issuer": None}, "failed"),
        ({"signed_at": "Verified by An Authority"}, "failed"),
        ({"signed_at": "2001-01-01T00:00:00Z"}, "passed"),
        (None, "failed"),
    ],
    ids=["identity", "issuer", "algorithm", "null-field", "text-as-time", "time", "second-entry"],
)
def test_both_judge_the_unsigned_members_entry_alike(
    built: dict[str, Any], request: pytest.FixtureRequest,
    change: dict[str, Any] | None, verdict: str,
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        manifest = json.loads(members["manifest.json"])
        if change is None:
            manifest["signatures"].append(_own_entry(manifest))
        else:
            _own_entry(manifest).update(change)
        members["manifest.json"] = json.dumps(manifest).encode()
        _refresh_manifest(members)

    bundle = _rewrite(built, f"own-entry-{request.node.callspec.id}", edit)
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == verdict, result["problems"]
    assert not any("An Authority" in p for p in result["problems"])


@pytest.mark.parametrize("source", ["corrected", "set"])
@pytest.mark.parametrize("key", ["artifacts", "attestations"])
@pytest.mark.parametrize("change", [{"verified_by": "An Authority"}, {"subject_count": True}])
def test_both_refuse_a_remark_in_an_unsigned_index_entry(
    built: dict[str, Any], request: pytest.FixtureRequest,
    source: str, key: str, change: dict[str, Any],
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        manifest = json.loads(members["manifest.json"])
        for entry in manifest[key]:
            if entry["path"] == "attestations/bundle.intoto.json":
                entry.update(change)
        members["manifest.json"] = json.dumps(manifest).encode()
        _refresh_manifest(members)

    bundle = _rewrite(built, f"index-{request.node.callspec.id}", edit, source)
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed", result["problems"]
    assert any(f"unsigned {key}[]" in p for p in result["problems"])


def _list_attestation_twice(members: dict[str, bytes]) -> None:
    manifest = json.loads(members["manifest.json"])
    manifest["attestations"].append(manifest["attestations"][0])
    members["manifest.json"] = json.dumps(manifest).encode()
    _refresh_manifest(members)


def _pad_certificate(members: dict[str, bytes]) -> None:
    members["signatures/run.cert"] = b"x" * (64 * 1024) + members["signatures/run.cert"]
    _refresh_manifest(members)


@pytest.mark.parametrize(
    ("edit", "problem"),
    [(_list_attestation_twice, "listed more than once"), (_pad_certificate, "larger than")],
)
def test_both_refuse_what_would_cost_the_verifier(
    built: dict[str, Any], edit: Edit, problem: str
) -> None:
    result = _same(built, _rewrite(built, edit.__name__, edit), built["key"])
    assert result["verdict"] == "failed"
    assert any(problem in line for line in result["problems"]), result["problems"]


def _unpack(members: dict[str, bytes]) -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads(members["manifest.json"])
    return manifest


def _relist(members: dict[str, bytes], manifest: dict[str, Any]) -> None:
    """List every member with its digest, as anyone can: the manifest is unsigned."""
    manifest["artifacts"] = [
        {"path": name, "sha256": "sha256:" + hashlib.sha256(data).hexdigest()}
        for name, data in members.items()
        if name != "manifest.json"
    ]
    members["manifest.json"] = json.dumps(manifest).encode()
    _refresh_manifest(members)


def _sign(
    built: dict[str, Any], members: dict[str, bytes], kind: str, predicate_type: str, digest: str
) -> None:
    """Attestation *kind* over *digest*, signed with the bundle's own key."""
    manifest = _unpack(members)
    path = f"attestations/{kind}.intoto.json"
    cert = f"signatures/{kind}.cert"
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": kind, "digest": {"sha256": digest}}],
        "predicateType": predicate_type,
        "predicate": {},
    }
    signer = LocalSigner(built["private"])
    envelope = dsse_sign(statement, signer)
    members[path] = json.dumps(envelope).encode()
    members[f"signatures/{kind}.sig"] = base64.b64decode(envelope["signatures"][0]["sig"])
    members[cert] = signer.public_pem
    manifest["attestations"] = [a for a in manifest["attestations"] if a["path"] != path]
    manifest["attestations"].append(
        {"path": path, "predicate_type": predicate_type, "subject_hashes": ["sha256:" + digest]}
    )
    manifest["signatures"] = [s for s in manifest["signatures"] if s["envelope_path"] != path]
    manifest["signatures"].append(
        {"envelope_path": path, "certificate_path": cert,
         "signature_path": f"signatures/{kind}.sig"}
    )  # fmt: skip
    _relist(members, manifest)


def _unclaimed_derived_file(built: dict[str, Any], members: dict[str, bytes]) -> None:
    members["derived/forged.json"] = b'{"verified": true}'
    _relist(members, _unpack(members))


def _only_a_lineage_statement(built: dict[str, Any], members: dict[str, bytes]) -> None:
    keep = "attestations/lineage.intoto.json"
    manifest = _unpack(members)
    manifest["attestations"] = [a for a in manifest["attestations"] if a["path"] == keep]
    manifest["signatures"] = [s for s in manifest["signatures"] if s["envelope_path"] == keep]
    manifest.pop("subject", None)
    manifest.pop("run_id", None)
    for name in [n for n in members if n.startswith("run-capsule/")]:
        del members[name]
    _relist(members, manifest)


def _wrong_chain_hash(built: dict[str, Any], members: dict[str, bytes]) -> None:
    _sign(built, members, "redaction", "https://novafabric.io/redaction-proof/v0", "0" * 64)


def _energy_without_receipts(built: dict[str, Any], members: dict[str, bytes]) -> None:
    _sign(built, members, "energy", "https://novafabric.io/energy-receipts/v0", "0" * 64)


def _unreadable_member_listed_as_unreadable(
    built: dict[str, Any], members: dict[str, bytes]
) -> None:
    manifest = _unpack(members)
    for entry in manifest["artifacts"]:
        if entry["path"] == "README.md":
            entry["sha256"] = "unreadable"
    members["manifest.json"] = json.dumps(manifest).encode()
    _refresh_manifest_hash_only(members)


def _refresh_manifest_hash_only(members: dict[str, bytes]) -> None:
    manifest = _unpack(members)
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    members["manifest.json"] = json.dumps(manifest).encode()


def _damage_crc(bundle: Path, name: str) -> None:
    """Change *name*'s CRC in both headers: the layout holds and the member cannot be read."""
    raw = bytearray(bundle.read_bytes())
    with zipfile.ZipFile(bundle) as zf:
        local = zf.getinfo(name).header_offset
    central = raw.rindex(name.encode()) - 46
    for at in (local + 14, central + 16):
        raw[at] ^= 0xFF
    bundle.write_bytes(bytes(raw))


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (_unclaimed_derived_file, "derived/forged.json is not named"),
        (_only_a_lineage_statement, "no verified run attestation"),
        (_wrong_chain_hash, "chain_hash"),
        (_energy_without_receipts, "energy-receipts.jsonl"),
    ],
)
def test_what_python_refuses_the_page_refuses(
    built: dict[str, Any], edit: Callable[[dict[str, Any], dict[str, bytes]], None], problem: str
) -> None:
    """A legacy bundle: no members statement stands between the edit and a pass."""
    name = edit.__name__.strip("_")
    bundle = _rewrite(built, name, lambda members: edit(built, members), source="legacy")
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed"
    assert any(problem in line for line in result["problems"]), result["problems"]


def test_a_member_that_cannot_be_read_matches_no_declared_digest(built: dict[str, Any]) -> None:
    edit = _unreadable_member_listed_as_unreadable
    bundle = _rewrite(
        built, "unreadable-listed", lambda members: edit(built, members), source="legacy"
    )
    _damage_crc(bundle, "README.md")
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed"
    assert any("artifact modified: README.md" in line for line in result["problems"])


def test_genuine_energy_receipts_and_carried_files_pass_in_both(
    built: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    capsule = sealed_capsule(tmp_path / "run")
    (capsule / "c2pa-manifest.json").write_text('{"claim_generator": "test"}', encoding="utf-8")
    signer = LocalSigner(built["private"])
    carried = EvidenceBundleBuilder(
        capsule, signer, tmp_path / "carried.zip", include_derived=True
    ).build()
    with zipfile.ZipFile(carried) as zf:
        assert "derived/c2pa-manifest.json" in zf.namelist()
    receipts = {"energy-receipts.jsonl": '{"measurement_source": "test"}\n'}
    measured = sealed_capsule(tmp_path / "measured", receipts)
    energy = EvidenceBundleBuilder(measured, signer, tmp_path / "energy.zip").build()
    with zipfile.ZipFile(energy) as zf:
        assert "attestations/energy.intoto.json" in zf.namelist()
    for bundle in (carried, energy):
        assert _same(built, bundle, built["key"])["verdict"] == "passed"


@pytest.mark.parametrize(
    ("case", "form", "accepted"),
    [
        ("no-final-newline", lambda pem: pem.rstrip(), True),
        ("crlf", lambda pem: pem.replace(b"\n", b"\r\n"), True),
        ("text-before", lambda pem: b"text\n" + pem, False),
        ("text-after", lambda pem: pem + b"text\n", False),
        ("newline-before", lambda pem: b"\n" + pem, False),
        ("newline-after", lambda pem: pem + b"\n", False),
        ("blank-line-inside", lambda pem: pem.replace(b"KEY-----\n", b"KEY-----\n\n", 1), False),
        ("space-inside", lambda pem: pem.replace(b"KEY-----\n", b"KEY-----\n ", 1), False),
        ("two-blocks", lambda pem: pem + pem, False),
    ],
)
def test_both_read_one_certificate_form(
    built: dict[str, Any], case: str, form: Callable[[bytes], bytes], accepted: bool
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        members["signatures/run.cert"] = form(members["signatures/run.cert"])
        _relist(members, _unpack(members))

    bundle = _rewrite(built, f"cert-{case}", edit, source="legacy")
    result = _same(built, bundle, built["key"])
    assert (result["verdict"] != "failed") is accepted, result["problems"]


def test_the_page_hashes_the_capsule_once_however_many_attestations_sign_it(
    built: dict[str, Any],
) -> None:
    def copies(count: int) -> dict[str, Any]:
        def edit(members: dict[str, bytes]) -> None:
            manifest = _unpack(members)
            path = "attestations/run.intoto.json"
            att = next(a for a in manifest["attestations"] if a["path"] == path)
            sig = next(s for s in manifest["signatures"] if s["envelope_path"] == path)
            for i in range(count):
                copy = f"attestations/copy-{i}.intoto.json"
                members[copy] = members[path]
                manifest["attestations"].append({**att, "path": copy})
                manifest["signatures"].append({**sig, "envelope_path": copy})
            _relist(members, manifest)

        return _same(built, _rewrite(built, f"copies-{count}", edit, source="legacy"), built["key"])

    one, many = copies(1), copies(21)
    assert one["verdict"] == many["verdict"] != "failed"
    # 20 more attestations: 20 more members to digest, and no more capsule roots.
    assert many["digests"] - one["digests"] <= 20


def test_another_signers_key_fails_in_both(built: dict[str, Any]) -> None:
    result = _same(built, built["corrected"], built["other_key"])
    assert (result["verdict"], result["signerTrust"]) == ("failed", "untrusted")


def test_non_ascii_manifest_hashes_as_python_does(built: dict[str, Any]) -> None:
    def edit(members: dict[str, bytes]) -> None:
        manifest = json.loads(members["manifest.json"])
        manifest["note \U0001f600 é"] = ['\u007f\t"\\', -0, 10**30, None, True]
        manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
        members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode()

    bundle = _rewrite(built, "unicode", edit, source="legacy")
    assert _same(built, bundle, built["key"])["verdict"] == "passed_signed_content_only"


def test_a_number_it_cannot_canonicalise_is_not_verified(built: dict[str, Any]) -> None:
    def edit(members: dict[str, bytes]) -> None:
        manifest = json.loads(members["manifest.json"])
        manifest["ratio"] = 0.5
        manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
        members["manifest.json"] = json.dumps(manifest).encode()

    result = _browser(built, _rewrite(built, "float", edit, source="legacy"), built["key"])
    assert result["verdict"] == "not_verified"
    assert result["checks"] == []


@pytest.mark.parametrize("missing", ["crypto", "DecompressionStream"])
def test_a_browser_without_a_needed_api_never_passes(built: dict[str, Any], missing: str) -> None:
    result = _browser(built, built["corrected"], built["key"], without=missing)
    assert result["verdict"] == "not_verified"


def test_an_unusable_trusted_key_is_never_ignored(built: dict[str, Any]) -> None:
    bad = built["root"] / "bad.pem"
    bad.write_text("not a key\n")
    assert _browser(built, built["corrected"], bad)["verdict"] == "not_verified"


@pytest.mark.parametrize("data", [b"", b"not a zip", b"PK\x05\x06" + b"\x00" * 18])
def test_junk_input_fails_without_crashing(built: dict[str, Any], data: bytes) -> None:
    junk = built["root"] / "junk.zip"
    junk.write_bytes(data)
    assert _browser(built, junk)["verdict"] == "failed"


def test_a_truncated_bundle_fails(built: dict[str, Any]) -> None:
    cut = built["root"] / "cut.zip"
    cut.write_bytes(built["corrected"].read_bytes()[:-10])
    assert _browser(built, cut, built["key"])["verdict"] == "failed"


def test_the_page_cannot_reach_the_network() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert "default-src 'none'" in page
    assert "connect-src" not in page  # nothing may widen default-src
    for forbidden in (
        r"\bfetch\(",
        "XMLHttpRequest",
        "WebSocket",
        "EventSource",
        "sendBeacon",
        r"\bimport\(",
        r"\ssrc=",
        r"<link\b",
        r"<form\b",
        "innerHTML",
    ):
        assert not re.search(forbidden, page), forbidden


# ── a capture that stopped part way ──────────────────────────────────────────────────────

_FINISHED_CHECK = "Capture finished (the manifest is the final one)"

#: A command whose manifest needs multi-line quoted YAML, and that only *mentions* the marker.
_AWKWARD = (
    'print("a: b # c")\n\n\nif True:\n\tx = "' + "long " * 40 + '"\n'
    "\tprint('é ☃ \\\\ metadata: capture_incomplete: yes')"
)


def _captured_bundle(
    built: dict[str, Any], tmp_path: Path, name: str, marker: dict[str, str], *, sealed: bool
) -> Path:
    """A bundle the real builder makes from a real capture."""
    capsule = _sealed_capture(tmp_path, name, marker, code=_AWKWARD)
    if not sealed:
        shutil.rmtree(capsule / ".seal")
    signer = LocalSigner(built["root"] / "keys" / "ed25519.pem")
    return EvidenceBundleBuilder(capsule, signer, built["root"] / f"{name}.zip").build()


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.mark.parametrize("sealed", [True, False])
def test_an_incomplete_capture_fails_in_both(
    built: dict[str, Any], tmp_path: Path, isolated_home: None, sealed: bool
) -> None:
    bundle = _captured_bundle(built, tmp_path, f"stopped-{sealed}", _MARKER, sealed=sealed)

    result = _same(built, bundle, built["key"])

    assert result["verdict"] == "failed"
    assert any(p.startswith("run-capsule/: incomplete capsule") for p in result["problems"])
    assert {c["name"]: c["status"] for c in result["checks"]}[_FINISHED_CHECK] == "failed"


@pytest.mark.parametrize("sealed", [True, False])
def test_a_finished_capture_passes_in_both(
    built: dict[str, Any], tmp_path: Path, isolated_home: None, sealed: bool
) -> None:
    bundle = _captured_bundle(built, tmp_path, f"finished-{sealed}", {}, sealed=sealed)

    result = _same(built, bundle, built["key"])

    assert result["verdict"] == "passed", result["problems"]
    assert {c["name"]: c["status"] for c in result["checks"]}[_FINISHED_CHECK] == "ok"


def test_a_capsule_set_names_the_member_that_stopped_in_both(
    built: dict[str, Any], tmp_path: Path, isolated_home: None
) -> None:
    done = _sealed_capture(tmp_path, "set-done", {})
    stopped = _sealed_capture(tmp_path, "set-stopped", _MARKER)
    run_id = yaml.safe_load((stopped / "capsule.yaml").read_text())["run_id"]
    signer = LocalSigner(built["root"] / "keys" / "ed25519.pem")
    out = built["root"] / "set-stopped.zip"
    CapsuleSetBundleBuilder([done, stopped], signer, out).build()

    result = _same(built, out, built["key"])

    named = [p.split(": ", 1)[0] for p in result["problems"] if "incomplete capsule" in p]
    assert named == [f"run-capsule/{run_id}/"]


def _with_manifest(built: dict[str, Any], name: str, text: str, **more: bytes) -> Path:
    files = {**_files(), "run-capsule/capsule.yaml": text.encode()}
    files.update({f"run-capsule/{k}": v for k, v in more.items()})
    return _make_bundle(built["root"] / f"form-{name}.zip", files)


_SHARED = ["x"]

#: Manifests that carry the marker, in forms the page reads.
_MARKED = {
    "yaml-dump": yaml.dump(
        {"run_id": "r1", "metadata": {"capture_incomplete": "stopped " * 40, "n": "a\n\nb"}}
    ),
    "anchored": yaml.dump({"a": _SHARED, "metadata": {"capture_incomplete": _SHARED}}),
    "quoted-key": "metadata:\n  'capture_incomplete': \"x\"\n",
    "space-before-colon": "metadata :\n  capture_incomplete : x\n",
    "complex-key": "metadata:\n  ? capture_incomplete\n  : x\n",
    "value-on-the-next-line": "metadata:\n  capture_incomplete:\n    x\n",
    "last-key-wins": "metadata: {}\nmetadata:\n  capture_incomplete: true\n",
    "escaped-key": 'metadata:\n  "capture\\x5fincomplete": x\n',
    "folded-key": 'metadata:\n  ? "capture_\\\n    incomplete"\n  : x\n',
}

#: Manifests that do not: nothing here may fail a bundle.
_UNMARKED = {
    "empty-string": "metadata:\n  capture_incomplete: ''\n",
    "false": "metadata:\n  capture_incomplete: false\n",
    "null": "metadata:\n  capture_incomplete: null\n",
    "zero": "metadata:\n  capture_incomplete: 0\n",
    "no-value": "metadata:\n  capture_incomplete:\n",
    "empty-metadata": "metadata: {}\n",
    "metadata-is-a-list": "metadata:\n- capture_incomplete: x\n",
    "one-level-deeper": "metadata:\n  sub:\n    capture_incomplete: x\n",
    "under-another-key": "other:\n  metadata:\n    capture_incomplete: x\n",
    "text-in-a-string": yaml.dump({"command": ["x\nmetadata:\n  capture_incomplete: y"]}),
    # Keys PyYAML writes double-quoted, with escapes.
    "escaped-keys": yaml.safe_dump(
        {"evidence_digests": {"outputs/\u00e9.txt": {"sha256": "x"}}, "metadata": {"a\nb": "v"}}
    ),
    "long-keys": yaml.dump(
        {
            "evidence_digests": {
                "outputs/" + "deep/" * 40 + "a file": {"sha256": "x", "size_bytes": 1}
            },
            "metadata": {"k": "v"},
        }
    ),
}

#: PyYAML reads the marker in each; the page does not read these forms and must say so.
_UNREAD = {
    "flow": "{metadata: {capture_incomplete: x}}\n",
    "unicode-line-break": "metadata:\n  note: a\u2028  capture_incomplete: x\n",
    "merge-key": "b: &b\n  capture_incomplete: x\nmetadata:\n  <<: *b\n",
    "block-scalar": "metadata:\n  capture_incomplete: |\n    x\n",
    "comment": "# note\nmetadata:\n  capture_incomplete: x\n",
    "crlf": "metadata:\r\n  capture_incomplete: x\r\n",
    "tag": "metadata:\n  capture_incomplete: !!str x\n",
}


@pytest.mark.parametrize("name", sorted(_MARKED))
def test_each_marked_manifest_fails_in_both(built: dict[str, Any], name: str) -> None:
    bundle = _with_manifest(built, name, _MARKED[name])
    assert _same(built, bundle, None)["verdict"] == "failed"


@pytest.mark.parametrize("name", sorted(_UNMARKED))
def test_each_unmarked_manifest_passes_in_both(built: dict[str, Any], name: str) -> None:
    bundle = _with_manifest(built, name, _UNMARKED[name])
    assert _same(built, bundle, None)["verdict"] == "passed_signed_content_only"


@pytest.mark.parametrize("name", sorted(_UNREAD))
def test_a_manifest_the_page_cannot_read_is_never_passed(
    built: dict[str, Any], name: str
) -> None:
    bundle = _with_manifest(built, name, _UNREAD[name])
    assert _python(bundle, None)[0] == "failed"

    result = _browser(built, bundle)

    assert result["verdict"] == "not_verified", result
    assert any("cannot tell whether the capture finished" in p for p in result["problems"])


def test_an_unread_manifest_does_not_hide_another_failure(built: dict[str, Any]) -> None:
    source = _with_manifest(built, "unread-and-edited", _UNREAD["comment"])
    members = _members_of(source)
    members["README.md"] = b"edited\n"
    source.write_bytes(_pack(members))

    assert _browser(built, source)["verdict"] == "failed"


def test_the_signed_marker_fails_in_both_when_the_copy_dropped_it(
    built: dict[str, Any],
) -> None:
    signed = json.dumps({"run_id": "r1", "metadata": _MARKER}).encode()
    envelope = {"payload": base64.b64encode(signed).decode(), "signatures": []}
    bundle = _with_manifest(
        built, "signed-only", "run_id: r1\n",
        **{".seal/manifest.dsse": json.dumps(envelope).encode()},
    )

    assert _same(built, bundle, None)["verdict"] == "failed"


# ── hostile archives: the bundle is untrusted input ──────────────────────────────────────

MIB = 1 << 20
#: What the page will hold in memory (``MAX_TOTAL_BYTES`` in the page); declare more and it refuses.
PAGE_TOTAL_CAP = 256 * MIB


def _members_of(bundle: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(bundle) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _pack(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # a duplicate name is the point of one test
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in members.items():
                zf.writestr(name, data)
    return buf.getvalue()


def _directory_entry(blob: bytes | bytearray, name: str) -> int:
    """Offset of *name*'s central-directory record."""
    end = bytes(blob).rfind(b"PK\x05\x06")
    count, _size, at = struct.unpack_from("<HII", blob, end + 10)
    for _ in range(count):
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", blob, at + 28)
        if bytes(blob[at + 46 : at + 46 + name_len]).decode() == name:
            return int(at)
        at += 46 + name_len + extra_len + comment_len
    raise AssertionError(f"{name} is not in the archive")


def _hostile(built: dict[str, Any], name: str, blob: bytes) -> dict[str, Any]:
    bundle: Path = built["root"] / f"hostile-{name}.zip"
    bundle.write_bytes(blob)
    return _browser(built, bundle, built["key"])


def test_a_member_declaring_more_than_the_page_holds_is_refused_unopened(
    built: dict[str, Any],
) -> None:
    """A deflate stream of zeros is ~1 KiB per MiB, so the file stays small. The page must
    answer from the directory's declared sizes, before it inflates anything.

    Catches: fails with the ``declared > MAX_TOTAL_BYTES`` guard removed."""
    members = _members_of(built["corrected"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        with zf.open("bomb.bin", "w") as handle:
            for _ in range(PAGE_TOTAL_CAP // MIB + 44):
                handle.write(bytes(MIB))
    assert len(buf.getvalue()) < 8 * MIB
    result = _hostile(built, "bomb", buf.getvalue())
    assert result["verdict"] == "not_verified"
    assert result["checks"] == []
    assert any("too large" in p for p in result["problems"])


def test_a_member_that_inflates_past_its_declared_size_is_damaged_not_trusted(
    built: dict[str, Any],
) -> None:
    """Regression pin, not a catch. The page also compares the inflated length and the CRC with
    the directory, so removing the streaming bound in ``inflate`` leaves this verdict unchanged;
    that bound limits memory, which this test does not measure."""
    members = _members_of(built["corrected"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            if name == "README.md":
                with zf.open(name, "w") as handle:
                    for _ in range(50):
                        handle.write(bytes(MIB))
            else:
                zf.writestr(name, data)
    blob = bytearray(buf.getvalue())
    at = _directory_entry(blob, "README.md")
    header = struct.unpack_from("<I", blob, at + 42)[0]
    struct.pack_into("<I", blob, at + 24, 10)  # directory: 10 bytes
    struct.pack_into("<I", blob, header + 22, 10)  # local header: 10 bytes
    bundle = built["root"] / "lying-size.zip"
    bundle.write_bytes(bytes(blob))
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed"
    assert "artifact modified: README.md" in result["problems"]


def test_overlapping_members_are_refused(built: dict[str, Any]) -> None:
    """Catches: fails with the ``o < previousEnd`` overlap check removed."""
    blob = bytearray(_pack(_members_of(built["corrected"])))
    first = _directory_entry(blob, "README.md")
    second = _directory_entry(blob, "run-capsule/env.lock")
    struct.pack_into("<I", blob, second + 42, struct.unpack_from("<I", blob, first + 42)[0])
    result = _hostile(built, "overlap", bytes(blob))
    assert result["verdict"] == "failed"
    assert "overlapping or missing member header" in result["problems"]


def test_a_duplicate_member_fails_in_both(built: dict[str, Any]) -> None:
    """Catches: fails with the duplicate-name tracking in ``readZip`` removed."""
    members = _members_of(built["corrected"])
    bundle = built["root"] / "duplicate.zip"
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in members.items():
                zf.writestr(name, data)
            zf.writestr("README.md", b"# a second README the first one hides\n")
    bundle.write_bytes(buf.getvalue())
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed"
    assert "duplicate archive member: README.md" in result["problems"]


def test_damaged_member_bytes_fail_in_both(built: dict[str, Any]) -> None:
    """Regression pin, not a catch of one guard. A flipped byte is rejected three ways (inflate or
    the length check, the CRC, and the artifact digest in the manifest); removing the CRC
    comparison alone leaves the verdict unchanged, so no single guard makes this fail."""
    blob = bytearray(_pack(_members_of(built["corrected"])))
    header = struct.unpack_from("<I", blob, _directory_entry(blob, "README.md") + 42)[0]
    name_len, extra_len = struct.unpack_from("<HH", blob, header + 26)
    blob[header + 30 + name_len + extra_len + 5] ^= 0xFF
    bundle = built["root"] / "damaged.zip"
    bundle.write_bytes(bytes(blob))
    result = _same(built, bundle, built["key"])
    assert result["verdict"] == "failed"
    assert "artifact modified: README.md" in result["problems"]


def test_a_zip64_archive_is_not_verified_rather_than_guessed_at(built: dict[str, Any]) -> None:
    """Catches: fails with the ``cdOffset === 0xffffffff`` marker check removed."""
    blob = bytearray(_pack(_members_of(built["corrected"])))
    end = bytes(blob).rfind(b"PK\x05\x06")
    struct.pack_into("<I", blob, end + 16, 0xFFFFFFFF)  # the ZIP64 "see the other record" marker
    result = _hostile(built, "zip64", bytes(blob))
    assert result["verdict"] == "not_verified"
    assert any("ZIP64" in p for p in result["problems"])


@pytest.mark.parametrize("keep", [0.0, 0.01, 0.5, 0.99])
def test_a_bundle_cut_anywhere_never_passes(built: dict[str, Any], keep: float) -> None:
    """Catches: fails with the end-of-directory check in ``readZip`` removed."""
    whole = built["corrected"].read_bytes()
    result = _hostile(built, f"cut-{keep}", whole[: int(len(whole) * keep)])
    assert result["verdict"] == "failed"
    assert result["problems"] == ["not a readable ZIP"]


@pytest.mark.parametrize("name", list(one_reading._ADDED))
def test_added_bytes_fail_in_both_verifiers(built: dict[str, Any], name: str) -> None:
    change, reason = one_reading._ADDED[name]
    bundle = built["root"] / f"added-{name}.zip"
    bundle.write_bytes(change(built["corrected"].read_bytes()))

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith((reason, "overlapping"))], result
    assert _python(bundle, None)[0] == "failed"


def test_a_member_name_that_unpacks_onto_another_fails_in_both_verifiers(
    built: dict[str, Any],
) -> None:
    bundle = built["root"] / "alias-name.zip"
    with zipfile.ZipFile(built["corrected"]) as src, zipfile.ZipFile(bundle, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        dst.writestr("./run-capsule/capsule.yaml", b"other: true\n")

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    reason = "bundle has a member name that is not a plain relative path"
    assert [p for p in result["problems"] if p.startswith(reason)], result
    assert _python(bundle, None)[0] == "failed"


def test_names_that_can_land_on_one_file_are_warned_about_in_both_verifiers(
    built: dict[str, Any],
) -> None:
    bundle = built["root"] / "case-alias.zip"
    with zipfile.ZipFile(built["corrected"]) as src, zipfile.ZipFile(bundle, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        dst.writestr("run-capsule/CAPSULE.yaml", b"other: true\n")

    result = _browser(built, bundle)

    with zipfile.ZipFile(bundle) as zf:
        assert result["warnings"] == zip_layout.name_warnings(zf)
    assert len(result["warnings"]) == 1


def test_a_member_marked_as_a_link_fails_in_both_verifiers(built: dict[str, Any]) -> None:
    bundle = built["root"] / "marked-as-link.zip"
    bundle.write_bytes(one_reading._marked_as(built["corrected"].read_bytes(), stat.S_IFLNK))

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith(one_reading._NOT_A_FILE)], result
    assert _python(bundle, None)[0] == "failed"


@pytest.mark.parametrize(
    "bit", [stat.S_ISUID, stat.S_ISGID, stat.S_ISVTX], ids=["setuid", "setgid", "sticky"]
)
def test_a_member_with_a_special_mode_bit_fails_in_both_verifiers(
    built: dict[str, Any], bit: int
) -> None:
    bundle = built["root"] / f"special-mode-{bit}.zip"
    bundle.write_bytes(one_reading._with_special_mode(built["corrected"].read_bytes(), bit))

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith(one_reading._SPECIAL_MODE)], result
    assert _python(bundle, None)[0] == "failed"


@pytest.mark.parametrize("field", list(one_reading._LOCAL_FIELDS))
def test_a_differing_member_header_fails_in_both_verifiers(
    built: dict[str, Any], field: str
) -> None:
    data = bytearray(built["corrected"].read_bytes())
    data[one_reading._second_member(bytes(data)) + one_reading._LOCAL_FIELDS[field]] ^= 0x01
    bundle = built["root"] / f"header-{field}.zip"
    bundle.write_bytes(bytes(data))

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith(one_reading._DISAGREE)], result
    assert _python(bundle, None)[0] == "failed"


@pytest.mark.parametrize("saturate", [True, False], ids=["deferring", "repeating"])
def test_a_well_formed_zip64_end_is_left_to_nova_verify(
    built: dict[str, Any], saturate: bool
) -> None:
    bundle = built["root"] / f"zip64-{saturate}.zip"
    bundle.write_bytes(one_reading._zip64(built["corrected"].read_bytes(), saturate=saturate))

    result = _browser(built, bundle)

    assert result["verdict"] == "not_verified", result
    assert any("ZIP64" in p for p in result["problems"]), result
    assert _python(bundle, None)[0] == "passed"


@pytest.mark.parametrize("saturate", [True, False], ids=["deferring", "repeating"])
@pytest.mark.parametrize("field", list(one_reading._END_FIELDS))
def test_a_differing_end_record_field_fails_in_both_verifiers(
    built: dict[str, Any], field: str, saturate: bool
) -> None:
    bundle = built["root"] / f"end-{field}-{saturate}.zip"
    bundle.write_bytes(
        one_reading._zip64(built["corrected"].read_bytes(), saturate=saturate, wrong=field)
    )

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith(one_reading._DISAGREE)], result
    assert _python(bundle, None)[0] == "failed"


def test_a_wrong_zip64_locator_offset_fails_in_the_browser(built: dict[str, Any]) -> None:
    data = bytearray(one_reading._zip64(built["corrected"].read_bytes()))
    data[len(data) - 22 - 12] ^= 0x01
    bundle = built["root"] / "locator.zip"
    bundle.write_bytes(bytes(data))

    result = _browser(built, bundle)

    assert result["verdict"] == "failed", result
    assert [p for p in result["problems"] if p.startswith(one_reading._OUTSIDE)], result


# Bundles from released versions, written by their own `nova export-evidence`. Downloads the
# releases from PyPI, so it runs only when asked for: pytest -m released_compat
_RELEASES = ("0.90.0", "0.100.0", "0.115.0")


def _released_env(home: Path) -> dict[str, str]:
    """No NovaFabric setting and no import path from this checkout."""
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("NOVAFABRIC_") and k not in ("PYTHONPATH", "VIRTUAL_ENV")
    }
    return {**env, "HOME": str(home), "NOVAFABRIC_HOME": str(home / "nova")}


@pytest.mark.released_compat
@pytest.mark.timeout(900)
@pytest.mark.parametrize("release", _RELEASES)
def test_a_released_version_s_bundles_still_verify(
    request: pytest.FixtureRequest, tmp_path: Path, release: str
) -> None:
    if "released_compat" not in request.config.getoption("markexpr"):
        pytest.skip("asked for with -m released_compat (downloads releases from PyPI)")
    assert shutil.which("node"), "this proof needs Node for the browser verifier"
    uv = shutil.which("uv")
    assert uv, "this proof needs uv"
    env = _released_env(tmp_path)

    def run(*args: str) -> str:
        done = subprocess.run(
            args, capture_output=True, text=True, timeout=600, env=env, cwd=tmp_path
        )
        assert done.returncode == 0, (args, done.stdout[-2000:], done.stderr[-2000:])
        return done.stdout

    venv = tmp_path / "venv"
    run(uv, "venv", "--python", sys.executable, str(venv))
    python = str(venv / "bin" / "python")
    run(uv, "pip", "install", "--python", python, f"novafabric=={release}")
    version = run(python, "-I", "-c", "import importlib.metadata as m; print(m.version('novafabric'))")
    assert version.strip() == release

    capsule = gc.materialise(gc.fixture_dirs()[0], tmp_path / "golden") / "corrected"
    keys = run(
        python, "-I", "-c",
        "import sys; from pathlib import Path; "
        "from novafabric.evidence.signing import generate_keypair; "
        "print(*generate_keypair(Path(sys.argv[1])), sep=chr(10))",
        str(tmp_path / "keys"),
    ).split()
    private, public = Path(keys[0]), Path(keys[1])
    (tmp_path / "harness.js").write_text(HARNESS)
    for name, options in (("plain", ()), ("custody", ("--with-custody", "--custodian", "compat"))):
        bundle = tmp_path / f"{name}.zip"
        run(
            str(venv / "bin" / "nova"), "export-evidence", str(capsule),
            "--output", str(bundle), "--key", str(private), "--no-timestamp", *options,
        )
        with zipfile.ZipFile(bundle) as zf:
            outcome = verify_bundle_archive(zf, trusted_public_pems=[public.read_bytes()])
        assert outcome.ok, (release, name, outcome.problems())
        result = _same({"root": tmp_path}, bundle, public)
        assert result["verdict"].startswith("passed"), (release, name, result["problems"])



def _never_passes_in_either(built: dict[str, Any], bundle: Path) -> dict[str, Any]:
    result = _browser(built, bundle, built["key"])
    assert result["verdict"] == "failed", result
    try:
        assert _python(bundle, built["key"])[0] == "failed"
    except (NotImplementedError, zipfile.BadZipFile, ValueError):
        pass  # nova verify refuses the archive outright
    return result


@pytest.mark.parametrize(
    ("case", "offset", "value"), [("version", 6, 64), ("patched-data", 8, 0x20)]
)
def test_a_zip_feature_python_refuses_the_page_refuses(
    built: dict[str, Any], case: str, offset: int, value: int
) -> None:
    blob = bytearray(_pack(_members_of(built["corrected"])))
    at = _directory_entry(blob, "README.md")
    header = struct.unpack_from("<I", blob, at + 42)[0]
    for where in (at + offset, header + offset - 2):
        struct.pack_into("<H", blob, where, struct.unpack_from("<H", blob, where)[0] | value)
    bundle = built["root"] / f"zip-{case}.zip"
    bundle.write_bytes(bytes(blob))
    _never_passes_in_either(built, bundle)


@pytest.mark.parametrize("where", ["statement", "envelope"])
def test_an_integer_python_will_not_parse_fails_in_both(
    built: dict[str, Any], where: str
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        path = "attestations/run.intoto.json"
        envelope = json.loads(members[path])
        huge = b'{"huge": ' + b"9" * 4301 + b", "
        if where == "statement":
            signer = LocalSigner(built["private"])
            payload = huge + base64.b64decode(envelope["payload"])[1:]
            envelope = dsse_sign_payload(payload, envelope["payloadType"], signer)
            members["signatures/run.sig"] = base64.b64decode(envelope["signatures"][0]["sig"])
        members[path] = json.dumps(envelope).encode()
        if where == "envelope":
            members[path] = huge + members[path][1:]
        _relist(members, _unpack(members))

    bundle = _rewrite(built, f"huge-int-{where}", edit, source="legacy")
    result = _never_passes_in_either(built, bundle)
    assert any("4300 digits" in p for p in result["problems"]), result["problems"]


def test_a_certificate_with_stray_base64_bits_fails_in_both(built: dict[str, Any]) -> None:
    def edit(members: dict[str, bytes]) -> None:
        cert = bytearray(members["signatures/run.cert"])
        at = cert.index(b"=") - 1
        alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        cert[at] = alphabet[alphabet.index(cert[at]) | 1]
        members["signatures/run.cert"] = bytes(cert)
        _relist(members, _unpack(members))

    _never_passes_in_either(built, _rewrite(built, "stray-bits", edit, source="legacy"))


def test_an_envelope_with_too_many_values_fails_in_both(built: dict[str, Any]) -> None:
    def edit(members: dict[str, bytes]) -> None:
        path = "attestations/run.intoto.json"
        padding = b'{"x": [' + b"0," * 2_000_000 + b"0], "
        members[path] = padding + members[path][1:]
        _relist(members, _unpack(members))

    result = _never_passes_in_either(
        built, _rewrite(built, "many-values", edit, source="legacy")
    )
    assert any("JSON values" in p for p in result["problems"]), result["problems"]


def _nested(containers: int) -> bytes:
    return b"[" * containers + b"]" * containers


@pytest.mark.parametrize("where", ["envelope", "payload"])
def test_a_deeply_nested_signed_manifest_fails_in_both(
    built: dict[str, Any], where: str
) -> None:
    signed = b'{"run_id": "r1", "x": ' + (_nested(250) if where == "payload" else b"1") + b"}"
    payload = base64.b64encode(signed)
    deep = _nested(250) if where == "envelope" else b"1"
    envelope = b'{"payload": "' + payload + b'", "signatures": [], "x": ' + deep + b"}"
    bundle = _with_manifest(
        built, f"deep-seal-{where}", "run_id: r1\n", **{".seal/manifest.dsse": envelope}
    )
    assert _same(built, bundle, None)["verdict"] == "failed"


@pytest.mark.parametrize(("containers", "verdict"), [(200, "passed_signed_content_only"), (201, "failed")])
def test_an_envelope_nesting_limit_is_the_same_in_both(
    built: dict[str, Any], containers: int, verdict: str
) -> None:
    def edit(members: dict[str, bytes]) -> None:
        path = "attestations/run.intoto.json"
        # The envelope object is one of the containers.
        members[path] = b'{"x": ' + _nested(containers - 1) + b", " + members[path][1:]
        _relist(members, _unpack(members))

    bundle = _rewrite(built, f"nesting-{containers}", edit, source="legacy")
    assert _same(built, bundle, built["key"])["verdict"] == verdict


def test_an_overlong_chain_hash_is_no_digest_in_either(built: dict[str, Any]) -> None:
    long = "0" * 130

    def edit(members: dict[str, bytes]) -> None:
        members["run-capsule/redaction-proof.json"] = json.dumps({"chain_hash": long}).encode()
        _sign(built, members, "redaction", "https://novafabric.io/redaction-proof/v0", long)

    bundle = _rewrite(built, "long-chain-hash", edit, source="legacy")
    result = _same(built, bundle, built["key"])
    assert any("chain_hash in" in p for p in result["problems"]), result["problems"]


def _repeat_in_manifest(members: dict[str, bytes]) -> None:
    body = members["manifest.json"].lstrip()
    members["manifest.json"] = b'{"subject": "shown instead", ' + body[1:]


def test_both_refuse_a_repeated_key_in_the_manifest(built: dict[str, Any]) -> None:
    bundle = _rewrite(built, "repeated-manifest-key", _repeat_in_manifest)

    result = _browser(built, bundle, built["key"])

    assert result["verdict"] == "failed"
    assert any("duplicate key" in p for p in result["problems"]), result["problems"]
    with pytest.raises(BundleArchiveError, match="a key is repeated"):
        _python(bundle, built["key"])


@pytest.mark.parametrize("case", SEAL_CASES)
def test_both_refuse_a_sealed_manifest_without_one_reading(
    built: dict[str, Any], case: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seal, why = SEAL_CASES[case]
    copy = tmp_path / "corrected"
    golden = built["root"] / "golden" / "corrected"
    shutil.copytree(golden, copy, ignore=shutil.ignore_patterns(".seal"))
    (copy / ".seal").mkdir()
    (copy / ".seal" / "manifest.dsse").write_bytes(seal)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "home" / "audit.jsonl"))
    monkeypatch.setattr(_seal_guard, "seal_is_valid_or_refuse", lambda *_a, **_k: False)
    bundle = EvidenceBundleBuilder(
        copy,
        LocalSigner(built["private"]),
        built["root"] / f"seal-{case}.zip",
        allow_unsafe_skips=True,  # the stand-in seal covers no file
    ).build()

    result = _same(built, bundle, built["key"])

    assert result["verdict"] == "failed"
    wanted = f"run-capsule/.seal/manifest.dsse {why}; not checked"
    assert any(wanted in p for p in result["problems"]), result["problems"]
