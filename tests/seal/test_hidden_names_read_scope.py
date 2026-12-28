"""Below ``admin`` a verdict names no hidden file, and stays the same verdict.

A hidden name is replaced by a numbered placeholder under the folders above it, so
lists keep their length and warnings stay warnings.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.bundle_verify import BundleSignatureReport
from novafabric.serve.hidden_names import HiddenNames, bundle_verify_below_admin, cut_line

from .test_evidence_download_read_scope import (  # noqa: F401
    BELOW_ADMIN,
    _build,
    _capsule,
    _client,
    _evidence_folder,
    _headers,
    _plant,
    _stored,
)
from .test_uncovered_evidence import _isolated, _seal  # noqa: F401

ADDED = "inputs/.planted-added"
CHANGED = ".planted-sealed"
LINK = ".planted-link"
PLACEHOLDER = "(hidden file "


@pytest.mark.parametrize(
    "line",
    [
        "artifact modified: run-capsule/.planted",
        "file not in manifest: run-capsule/outputs/.cache/a b.txt",
        "members: derived/.planted differs from the digest the members statement signs",
        "artifact missing: run-capsule/.seal/.planted",
        "cannot list the directory '.planted': files added to it were not checked",
    ],
)
def test_a_line_naming_a_hidden_file_keeps_no_detail(line: str) -> None:
    assert "planted" not in cut_line(line) and ".cache" not in cut_line(line)
    assert "admin" in cut_line(line)


@pytest.mark.parametrize(
    "line",
    [
        "artifact modified: run-capsule/outputs/result.txt",
        "artifact modified: run-capsule/.seal/manifest.dsse",
        "artifact modified: run-capsule/r1/.seal/manifest.dsse",
        "No .seal/ directory. Nothing was checked.",
        ".seal is not a directory",
        ".seal holds no manifest.dsse",
        "cannot list the directory '.': files added to it were not checked",
        "capsule is not sealed, .seal.unsealed-20261227T000000Z/ is a kept seal",
        "the bundle lists no attestations.",
    ],
)
def test_other_lines_are_as_they_were(line: str) -> None:
    assert cut_line(line, ["run-capsule/", "run-capsule/r1/", ""]) == line


@pytest.mark.parametrize(
    "name",
    [
        "run-capsule/inputs/.seal/planted.txt",
        "run-capsule/.seal/.planted",
        ".seal~planted",
        ".seal planted.txt",
        ". planted",
        ".seal.unsealed-planted",
        ".seal.unsealed-20261227T000000Z/planted.txt",
    ],
)
def test_only_the_seal_folder_itself_is_not_hidden(name: str) -> None:
    line = cut_line(f"artifact modified: {name}", ["run-capsule/"])

    assert line == "artifact modified: details name a hidden file, shown to admin only"


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("evidence file missing: inputs/prod.env", "evidence file missing: inputs/prod.env"),
        ("evidence file missing: .env", "evidence file missing: (hidden file 1)"),
        (".env is inside the capsule", "(hidden file 1) is inside the capsule"),
        ("cannot read '.env'", "cannot read '(hidden file 1)'"),
    ],
)
def test_a_name_is_replaced_only_where_it_begins(line: str, shown: str) -> None:
    assert HiddenNames().line(line, [".env"]) == shown


def test_a_placeholder_keeps_the_folders_above_and_is_the_same_for_one_file() -> None:
    hidden = HiddenNames()

    assert hidden.capsule_file("inputs/.a") == "inputs/(hidden file 1)"
    assert hidden.capsule_file(".b/c") == "(hidden file 2)"
    assert hidden.capsule_file("inputs/.a") == "inputs/(hidden file 1)"
    assert hidden.capsule_file(".seal/manifest.dsse") == ".seal/manifest.dsse"
    assert hidden.member("run-capsule/r1/.a", ["run-capsule/r1/"]) == (
        "run-capsule/r1/(hidden file 3)"
    )


def test_unsigned_members_keep_their_number() -> None:
    fields = {"unsigned_members": ["README.md", "run-capsule/.planted"], "seal_notes": []}

    shown = bundle_verify_below_admin(
        fields, BundleSignatureReport(capsule_copies=["run-capsule/"])
    )

    assert shown["unsigned_members"] == ["README.md", "run-capsule/(hidden file 1)"]


def _post(client: Any, url: str, scope: str, **body: Any) -> dict[str, Any]:
    response = client.post(url, headers=_headers(scope), json=body or None)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def _sealed_then_added(tmp_path: Path) -> Path:
    capsule = _capsule(tmp_path)
    _seal(capsule, tmp_path)
    _plant(capsule, (ADDED,))
    return capsule


@pytest.mark.parametrize("scope", BELOW_ADMIN)
def test_the_bundle_verdict_names_no_hidden_file_in_its_seal_notes(
    tmp_path: Path, scope: str
) -> None:
    capsule = _sealed_then_added(tmp_path)
    client = _client(tmp_path)
    url = f"/api/evidence/{_build(client, capsule)}/verify"

    whole = _post(client, url, "admin")
    shown = _post(client, url, scope)

    assert ".planted-added" in json.dumps(whole["seal_notes"])
    assert "planted" not in json.dumps(shown)
    assert f"inputs/{PLACEHOLDER}" in json.dumps(shown["seal_notes"])
    assert len(shown["seal_notes"]) == len(whole["seal_notes"])
    assert shown["valid"] == whole["valid"]


def test_the_bundle_verdict_names_no_hidden_file_in_its_errors(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, hidden=(CHANGED,))
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)
    with zipfile.ZipFile(_stored(bundle_id)) as zf:
        members = {name: zf.read(name) for name in zf.namelist()}
    members[f"run-capsule/{CHANGED}"] = b"changed"
    with zipfile.ZipFile(_stored(bundle_id), "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    url = f"/api/evidence/{bundle_id}/verify"

    whole = _post(client, url, "admin")
    shown = _post(client, url, "read")

    assert CHANGED in json.dumps(whole["errors"])
    assert "planted" not in json.dumps(shown)
    assert "artifact modified: details name a hidden file, shown to admin only" in shown["errors"]
    assert shown["valid"] is False


@pytest.mark.parametrize("scope", BELOW_ADMIN)
def test_the_run_verdict_names_no_hidden_file(tmp_path: Path, scope: str) -> None:
    capsule = _capsule(tmp_path, hidden=(CHANGED,))
    _seal(capsule, tmp_path)
    (capsule / CHANGED).write_text("changed after sealing")
    _plant(capsule, (ADDED,))
    client = _client(tmp_path)
    url = f"/api/runs/{capsule.name}/verify"

    whole = _post(client, url, "admin")
    shown = _post(client, url, scope)

    for name in (CHANGED, ".planted-added"):
        assert name in json.dumps(whole)
    assert "planted" not in json.dumps(shown)
    for key in ("errors", "binding_errors", "not_covered_by_seal", "special_entries"):
        assert len(shown[key]) == len(whole[key]), key
    assert any(
        line.startswith(f"evidence file modified after sealing: {PLACEHOLDER}")
        for line in shown["binding_errors"]
    )
    assert any(path.startswith(f"inputs/{PLACEHOLDER}") for path in shown["not_covered_by_seal"])
    assert shown["valid"] is whole["valid"] is False


@pytest.mark.parametrize("scope", ["operate", "admin"])
def test_the_export_answer_names_hidden_files_to_admin_only(
    tmp_path: Path, scope: str
) -> None:
    capsule = _sealed_then_added(tmp_path)

    body = _post(_client(tmp_path), f"/api/evidence/{capsule.name}", scope, confirmed=True)

    notes = json.dumps(body["seal_notes"])
    assert (".planted-added" in notes) is (scope == "admin")
    assert (f"inputs/{PLACEHOLDER}" in notes) is (scope != "admin")


def _unsealed(tmp_path: Path, kept: str, record: str | None = None) -> str:
    """A sealed capsule whose seal was renamed to *kept*, with this unseal record."""
    capsule = _capsule(tmp_path)
    _seal(capsule, tmp_path)
    (capsule / ".seal").rename(capsule / kept)
    if record is not None:
        (capsule / "unseal-record.json").write_text(record)
    return f"/api/runs/{capsule.name}/verify"


@pytest.mark.parametrize("record", [None, "not json"], ids=["no-record", "unusable-record"])
@pytest.mark.parametrize("scope", BELOW_ADMIN)
def test_an_unsealed_answer_names_no_hidden_kept_folder(
    tmp_path: Path, scope: str, record: str | None
) -> None:
    url = _unsealed(tmp_path, ".seal.unsealed-planted", record)
    client = _client(tmp_path)

    whole = _post(client, url, "admin")
    shown = _post(client, url, scope)

    assert "unsealed-planted" in json.dumps(whole)
    assert "planted" not in json.dumps(shown)
    assert PLACEHOLDER in shown["message"]


def test_the_folder_novafabric_renames_a_seal_to_keeps_its_name(tmp_path: Path) -> None:
    kept = ".seal.unsealed-20261227T000000Z"
    url = _unsealed(tmp_path, kept)

    shown = _post(_client(tmp_path), url, "read")

    assert shown["kept_seals"] == [kept]
    assert kept in shown["message"]


def test_the_recorded_reason_of_an_unseal_names_no_hidden_file(tmp_path: Path) -> None:
    kept = ".seal.unsealed-20261227T000000Z"
    event = {
        "unsealed_at": "2026-12-27T00:00:00Z",
        "unsealed_by": "operator",
        "reason": "rotated because .planted-secret leaked",
        "command": "nova redact",
        "seal_moved_to": kept,
        "seal_verified_before_removal": True,
    }
    url = _unsealed(tmp_path, kept, json.dumps({"schema_version": "1", "events": [event]}))
    client = _client(tmp_path)

    whole = _post(client, url, "admin")
    shown = _post(client, url, "read")

    assert whole["unseal"]["reason"] == event["reason"]
    assert "planted" not in json.dumps(shown)
    assert shown["unseal"]["command"] == "nova redact"
    assert shown["unseal"]["seal_moved_to"] == kept


@pytest.mark.parametrize("scope", BELOW_ADMIN)
def test_the_refusal_of_a_linked_capsule_names_no_hidden_file(tmp_path: Path, scope: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / LINK).symlink_to(tmp_path)
    client = _client(tmp_path)
    url = f"/api/runs/{capsule.name}/verify"

    whole = client.post(url, headers=_headers("admin"))
    shown = client.post(url, headers=_headers(scope))

    assert whole.status_code == shown.status_code == 403
    assert LINK in whole.json()["detail"]
    assert "planted" not in shown.text
    assert PLACEHOLDER in shown.json()["detail"]
