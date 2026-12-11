"""The offline browser verifier agrees with ``verify_bundle_archive`` and never over-claims.

``docs/browser-verifier/bundle-verifier.html`` is a port of the Python recipe. Its inline
script is run here in Node, over bundles built by the real builders from the golden capsules,
and compared with the Python verdict. Skipped when Node 22+ is not installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import _golden_capsule as gc
import pytest

from novafabric.evidence.bundle import (
    CapsuleSetBundleBuilder,
    EvidenceBundleBuilder,
    _canonical_manifest_hash,
)
from novafabric.evidence.bundle_verify import verify_bundle_archive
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
new Function(source)();
const key = process.argv[4] ? fs.readFileSync(process.argv[4], "utf8") : "";
globalThis.NovaBundleVerifier.verifyBundle(new Uint8Array(fs.readFileSync(process.argv[3])), key)
  .then((r) => process.stdout.write(JSON.stringify(r)));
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
        }
        mp.setattr(EvidenceBundleBuilder, "_SIGN_MEMBERS", False)
        bundles["legacy"] = EvidenceBundleBuilder(corrected, signer, root / "legacy.zip").build()
    finally:
        mp.undo()
    (root / "harness.js").write_text(HARNESS)
    return {"root": root, "key": public, "other_key": other_public, **bundles}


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


@pytest.mark.parametrize(
    "edit",
    [_edit_capsule, _forge_capsule, _forge_readme, _add_file, _drop_file, _strip_members_statement],
)
def test_tampered_bundles_fail_in_both(built: dict[str, Any], edit: Edit) -> None:
    bundle = _rewrite(built, edit.__name__, edit)
    assert _same(built, bundle, built["key"])["verdict"] == "failed"


def test_another_signers_key_fails_in_both(built: dict[str, Any]) -> None:
    result = _same(built, built["corrected"], built["other_key"])
    assert (result["verdict"], result["signerTrust"]) == ("failed", "untrusted")


def test_non_ascii_manifest_hashes_as_python_does(built: dict[str, Any]) -> None:
    def edit(members: dict[str, bytes]) -> None:
        manifest = json.loads(members["manifest.json"])
        manifest["note \U0001f600 é"] = ["\u007f\t\"\\", -0, 10**30, None, True]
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
def test_a_browser_without_a_needed_api_never_passes(
    built: dict[str, Any], missing: str
) -> None:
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
