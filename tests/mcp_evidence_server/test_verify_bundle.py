"""``verify_bundle``: an Evidence Bundle in scope is checked offline, and never past scope."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.signing import generate_keypair
from novafabric.mcp import evidence_tools
from novafabric.mcp.evidence_server import EvidenceServer
from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError
from novafabric.serve import evidence_verify

from .conftest import PROMPT, snapshot, write_bundle


def _scope(*roots: Path) -> EvidenceScope:
    return EvidenceScope.from_paths(list(roots))


@pytest.fixture
def bundle(runs: Path, tmp_path: Path) -> Path:
    return write_bundle(runs, tmp_path / "work")


def _refusal(scope: EvidenceScope, name: object, root: object = None) -> str:
    with pytest.raises(EvidenceToolError) as caught:
        scope.verify_bundle(name, root)
    return caught.value.code


def _rewrite(src: Path, dest: Path, member: str) -> None:
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == member:
                data = data + b"changed"
            zout.writestr(info, data)


def test_a_good_bundle_verifies_and_says_the_signer_is_unanchored(
    runs: Path, bundle: Path
) -> None:
    before = snapshot(runs)
    result = _scope(runs).verify_bundle("run.zip")
    assert result["valid"] is True, result["errors"]
    assert result["errors"] == []
    assert result["signer_trust"] == "unanchored"
    assert (result["root"], result["bundle"]) == (0, "run.zip")
    assert result["run_ids"] == ["r-bundle"]
    assert "offline" in result["verification_level"]
    text = json.dumps(result)
    assert PROMPT not in text and str(runs) not in text
    assert snapshot(runs) == before


def test_a_changed_artifact_is_not_valid(runs: Path, bundle: Path) -> None:
    _rewrite(bundle, runs / "changed.zip", "run-capsule/model-calls.jsonl")
    result = _scope(runs).verify_bundle("changed.zip")
    assert result["valid"] is False
    assert result["artifacts_ok"] is False
    assert any("model-calls.jsonl" in line for line in result["errors"])


@pytest.mark.parametrize(("own_key", "trust", "valid"), [
    (True, "anchored", True),
    (False, "untrusted", False),
])
def test_the_operators_trust_list_decides_who_may_sign(
    runs: Path,
    bundle: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    own_key: bool,
    trust: str,
    valid: bool,
) -> None:
    public = tmp_path / "work" / "keys" / "ed25519.pub.pem"
    if not own_key:
        _private, public = generate_keypair(tmp_path / "other")
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(public))
    result = _scope(runs).verify_bundle("run.zip")
    assert (result["signer_trust"], result["valid"]) == (trust, valid)


def test_an_unusable_trust_list_is_an_error_never_no_anchor(
    runs: Path, bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "no-such-keys.pem"
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(missing))
    with pytest.raises(EvidenceToolError) as caught:
        _scope(runs).verify_bundle("run.zip")
    assert caught.value.code == "bundle_unreadable"
    assert str(tmp_path) not in caught.value.message


@pytest.mark.parametrize(
    "name", ["../run.zip", "/etc/passwd.zip", "a/run.zip", "run.tar", "", "a\x00.zip", 7, None]
)
def test_only_a_zip_file_name_is_accepted(runs: Path, bundle: Path, name: Any) -> None:
    assert _refusal(_scope(runs), name) == "invalid_argument"


def test_a_link_out_of_scope_is_not_followed(runs: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (runs / "linked.zip").symlink_to(write_bundle(outside, tmp_path / "work"))
    assert _refusal(_scope(runs), "linked.zip") == "outside_scope"


def test_what_cannot_be_read_is_refused(runs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scope = _scope(runs)
    assert _refusal(scope, "missing.zip") == "bundle_not_found"
    (runs / "garbage.zip").write_bytes(b"not a zip")
    assert _refusal(scope, "garbage.zip") == "bundle_unreadable"
    (runs / "folder.zip").mkdir()
    assert _refusal(scope, "folder.zip") == "bundle_unreadable"
    os.mkfifo(runs / "pipe.zip")
    assert _refusal(scope, "pipe.zip") == "bundle_unreadable"
    with zipfile.ZipFile(runs / "empty.zip", "w"):
        pass
    assert _refusal(scope, "empty.zip") == "bundle_unreadable"
    monkeypatch.setattr(evidence_tools, "MAX_BUNDLE_BYTES", 4)
    assert _refusal(scope, "garbage.zip") == "bundle_unreadable"


@pytest.mark.parametrize(
    ("limit", "value"), [("MAX_VERIFY_UNCOMPRESSED_BYTES", 1 << 20), ("MAX_VERIFY_MEMBERS", 3)]
)
def test_a_small_file_that_inflates_past_the_limits_is_refused_unread(
    runs: Path, bundle: Path, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    with zipfile.ZipFile(bundle, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", bytes(4 << 20))
    assert bundle.stat().st_size < 1 << 20  # the file-size limit does not catch it
    opened: list[object] = []

    def record(_self: zipfile.ZipFile, name: object, *_: object, **__: object) -> Any:
        opened.append(name)
        raise AssertionError("a member was read before the limits were checked")

    monkeypatch.setattr(zipfile.ZipFile, "open", record)
    monkeypatch.setattr(evidence_verify, limit, value)
    with pytest.raises(EvidenceToolError) as caught:
        _scope(runs).verify_bundle("run.zip")
    assert caught.value.code == "bundle_unreadable"
    assert "BundleTooLargeError" in caught.value.message
    assert opened == []


def test_a_name_in_two_scopes_needs_root(tmp_path: Path) -> None:
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
        (root / "same.zip").write_bytes(b"x")
    assert _refusal(_scope(*roots), "same.zip") == "ambiguous_bundle"
    assert _refusal(_scope(*roots), "same.zip", 1) == "bundle_unreadable"


def test_the_server_serves_it_as_a_read_only_tool(runs: Path, bundle: Path) -> None:
    server = EvidenceServer(_scope(runs))
    assert server.handle_message(
        {"jsonrpc": "2.0", "id": 0, "method": "initialize",
         "params": {"protocolVersion": "2025-11-25"}}
    )
    response = server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "verify_bundle", "arguments": {"bundle": "run.zip"}}}
    )
    assert response is not None
    assert response["result"]["isError"] is False
    assert response["result"]["structuredContent"]["valid"] is True
