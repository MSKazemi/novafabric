"""No tool presents tampered, uncovered or incomplete evidence as good.

A summary, a diff and a lineage page do not run the full seal verification, so
each has to say what it could not vouch for: a capture that stopped part way or
recorded tampering, and lineage bytes that are not the ones the seal signed.
"""

from __future__ import annotations

import base64
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capsule._unseal import UnsealEvent, UnsealRecord
from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError

from .conftest import seal, snapshot, write_capsule


def _edge(run_id: str) -> str:
    record = {
        "edge_id": run_id,
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": "run-a"},
        "target": {"kind": "run", "run_id": run_id},
    }
    return json.dumps(record) + "\n"


def _scope(runs: Path) -> EvidenceScope:
    return EvidenceScope.from_paths([runs])


def _sealed_with_lineage(runs: Path, work: Path, name: str, text: str | None) -> Path:
    capsule = write_capsule(runs, name)
    if text is not None:
        (capsule / "lineage.jsonl").write_text(text)
    seal(capsule, work)
    return capsule


def _ids(result: dict[str, Any]) -> list[str]:
    return [edge["edge_id"] for edge in result["edges"]]


# -- lineage against the seal -------------------------------------------------


def test_lineage_the_seal_signed_is_returned_as_matching(runs: Path, tmp_path: Path) -> None:
    _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    result = _scope(runs).get_capsule_lineage("c")
    assert result["seal_check"] == "match"
    assert _ids(result) == ["real"]


def test_lineage_of_an_unsealed_capsule_says_unsealed(runs: Path) -> None:
    (write_capsule(runs, "c") / "lineage.jsonl").write_text(_edge("real"))
    result = _scope(runs).get_capsule_lineage("c")
    assert (result["sealed"], result["seal_check"]) == (False, "unsealed")
    assert _ids(result) == ["real"]


def test_lineage_edited_after_sealing_returns_no_edges(runs: Path, tmp_path: Path) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    (capsule / "lineage.jsonl").write_text(_edge("forged"))
    result = _scope(runs).get_capsule_lineage("c")
    assert result["seal_check"] == "modified"
    assert (result["edges"], result["count"], result["next_cursor"]) == ([], 0, None)
    assert "forged" not in json.dumps(result)


def test_lineage_added_after_sealing_returns_no_edges(runs: Path, tmp_path: Path) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", None)
    (capsule / "lineage.jsonl").write_text(_edge("forged"))
    result = _scope(runs).get_capsule_lineage("c")
    assert result["seal_check"] == "not_covered"
    assert result["edges"] == []


@pytest.mark.parametrize("replacement", ["absent", "link"])
def test_signed_lineage_that_is_gone_is_missing(
    runs: Path, tmp_path: Path, replacement: str
) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    (capsule / "lineage.jsonl").unlink()
    if replacement == "link":
        outside = tmp_path / "outside.jsonl"
        outside.write_text(_edge("forged"))
        (capsule / "lineage.jsonl").symlink_to(outside)
    result = _scope(runs).get_capsule_lineage("c")
    assert result["seal_check"] == "missing"
    assert result["edges"] == []


def test_a_sealed_capsule_without_lineage_matches(runs: Path, tmp_path: Path) -> None:
    _sealed_with_lineage(runs, tmp_path / "w", "c", None)
    result = _scope(runs).get_capsule_lineage("c")
    assert (result["lineage_file"], result["seal_check"]) == ("absent", "match")


def test_an_envelope_whose_signature_fails_is_not_read(
    runs: Path, tmp_path: Path
) -> None:
    """A rewritten payload must not be trusted for the digest it names."""
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    (capsule / "lineage.jsonl").write_text(_edge("forged"))
    other = _sealed_with_lineage(runs, tmp_path / "w", "other", _edge("forged"))
    envelope = json.loads((capsule / ".seal" / "manifest.dsse").read_bytes())
    donor = json.loads((other / ".seal" / "manifest.dsse").read_bytes())
    payload = json.loads(base64.b64decode(envelope["payload"]))
    payload["evidence_digests"]["lineage.jsonl"] = json.loads(
        base64.b64decode(donor["payload"])
    )["evidence_digests"]["lineage.jsonl"]
    envelope["payload"] = base64.b64encode(json.dumps(payload).encode()).decode()
    (capsule / ".seal" / "manifest.dsse").write_text(json.dumps(envelope))

    scope = _scope(runs)
    for read in (
        lambda: scope.get_capsule_lineage("c"),
        lambda: scope.get_capsule_summary("c"),
        lambda: scope.diff_capsules("c", "other"),
    ):
        with pytest.raises(EvidenceToolError) as refused:
            read()
        assert refused.value.code == "capsule_unreadable"
    assert scope.verify_capsule("c")["valid"] is False


def test_a_seal_directory_without_an_envelope_is_not_unsealed(
    runs: Path, tmp_path: Path
) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    (capsule / ".seal" / "manifest.dsse").unlink()
    result = _scope(runs).get_capsule_lineage("c")
    assert result["seal_check"] == "seal_invalid"
    assert result["edges"] == []


# -- incomplete and tampered captures -----------------------------------------


def _read_tools(scope: EvidenceScope, name: str) -> list[dict[str, Any]]:
    """The part of each non-verifying tool's result that describes *name*."""
    diff = scope.diff_capsules(name, name)
    return [
        scope.get_capsule_summary(name),
        diff["a"],
        diff["b"],
        scope.get_capsule_lineage(name),
    ]


@pytest.mark.parametrize("marker", ["capture_incomplete", "capture_tampered"])
def test_every_read_tool_flags_a_marked_capture(runs: Path, marker: str) -> None:
    write_capsule(runs, "c", metadata={marker: "free text that stays withheld"})
    for view in _read_tools(_scope(runs), "c"):
        assert view[marker] is True
        assert "free text" not in json.dumps(view)


def test_every_read_tool_reports_a_finished_capture_as_unmarked(runs: Path) -> None:
    write_capsule(runs, "c")
    for view in _read_tools(_scope(runs), "c"):
        assert (view["capture_incomplete"], view["capture_tampered"]) == (False, False)


def test_a_sealed_capsule_marked_incomplete_does_not_verify(
    runs: Path, tmp_path: Path
) -> None:
    capsule = write_capsule(runs, "c", metadata={"capture_incomplete": "x"})
    seal(capsule, tmp_path / "w")
    result = _scope(runs).verify_capsule("c")
    assert (result["valid"], result["capture_incomplete"]) == (False, True)
    assert any("incomplete capsule" in error for error in result["errors"])


def test_verify_names_an_unsealed_capture_that_stopped_part_way(runs: Path) -> None:
    write_capsule(runs, "c", metadata={"capture_incomplete": "x"})
    result = _scope(runs).verify_capsule("c")
    assert (result["valid"], result["capture_incomplete"]) == (False, True)
    assert any("incomplete capsule" in error for error in result["errors"])


def test_verify_names_the_files_the_seal_does_not_cover(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    (sealed(runs, "c") / "added.txt").write_text("late")
    result = _scope(runs).verify_capsule("c")
    assert result["not_covered_by_seal"] == {
        "names": ["added.txt"],
        "count": 1,
        "truncated": False,
    }
    assert result["completeness"] == "not_checked"


def test_verify_reports_no_coverage_list_for_an_unsealed_capsule(runs: Path) -> None:
    write_capsule(runs, "c")
    result = _scope(runs).verify_capsule("c")
    assert (result["not_covered_by_seal"], result["completeness"]) == (None, "not_checked")


# -- a removed or renamed seal -------------------------------------------------

_KEPT = ".seal.unsealed-20260101T000000Z"


def _seal_gone(runs: Path, work: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> Path:
    """A sealed capsule whose ``.seal/`` was then deleted or renamed, with no record."""
    capsule = _sealed_with_lineage(runs, work, "c", _edge("real"))
    if how == "removed":
        # Only the log can tell: point this host at the one the seal is in.
        monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(work / "c-merkle.db"))
        shutil.rmtree(capsule / ".seal")
    else:
        (capsule / ".seal").rename(capsule / _KEPT)
    return capsule


@pytest.mark.parametrize("how", ["removed", "renamed"])
def test_verify_reads_a_removed_seal_as_tampered(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _seal_gone(runs, tmp_path / "w", monkeypatch, how)
    before = snapshot(tmp_path)

    result = _scope(runs).verify_capsule("c")

    assert (result["valid"], result["sealed"], result["tampered"]) == (False, False, True)
    expected = "tampering" if how == "removed" else "removed seal"
    assert any(expected in error for error in result["errors"])
    assert snapshot(tmp_path) == before  # the log is only read


@pytest.mark.parametrize("how", ["removed", "renamed"])
def test_every_read_tool_reads_a_removed_seal_as_tampered(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _seal_gone(runs, tmp_path / "w", monkeypatch, how)

    for view in _read_tools(_scope(runs), "c"):
        assert (view["sealed"], view["tampered"]) == (False, True)


@pytest.mark.parametrize("how", ["removed", "renamed"])
def test_lineage_of_a_removed_seal_returns_no_edges(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _seal_gone(runs, tmp_path / "w", monkeypatch, how)

    result = _scope(runs).get_capsule_lineage("c")

    assert result["seal_check"] == "seal_removed"
    assert (result["edges"], result["count"], result["run_links"]) == ([], 0, {})


def test_a_never_sealed_capsule_is_not_called_tampered(runs: Path) -> None:
    write_capsule(runs, "c")
    scope = _scope(runs)

    for view in [*_read_tools(scope, "c"), scope.verify_capsule("c")]:
        assert "tampered" not in view


def test_a_seal_removed_on_the_record_is_not_called_tampered(
    runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _seal_gone(runs, tmp_path / "w", monkeypatch, "renamed")
    event = {
        "unsealed_at": "2026-01-01T00:00:00Z",
        "unsealed_by": "operator",
        "reason": "test removal",
        "command": "nova redact --force-unseal",
        "seal_moved_to": _KEPT,
        "seal_verified_before_removal": True,
    }
    record = UnsealRecord(events=[UnsealEvent(**event)])
    (capsule / "unseal-record.json").write_text(record.model_dump_json())
    scope = _scope(runs)

    for view in [*_read_tools(scope, "c"), scope.verify_capsule("c")]:
        assert view["sealed"] is False
        assert "tampered" not in view


@pytest.mark.parametrize("how", ["emptied", "linked", "dangling"])
def test_every_tool_reads_a_seal_without_a_signed_manifest_as_tampered(
    runs: Path, tmp_path: Path, how: str
) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    moved = tmp_path / "moved-seal"
    (capsule / ".seal").rename(moved)
    if how == "emptied":
        (capsule / ".seal").mkdir()
    else:
        target = tmp_path / "empty"
        if how == "linked":
            target.mkdir()
        (capsule / ".seal").symlink_to(target)
    scope = _scope(runs)

    for view in _read_tools(scope, "c"):
        assert (view["sealed"], view["tampered"]) == (False, True)
    verified = scope.verify_capsule("c")
    assert (verified["valid"], verified["tampered"]) == (False, True)
    lineage = scope.get_capsule_lineage("c")
    assert lineage["seal_check"] == "seal_invalid"
    assert (lineage["edges"], lineage["run_links"]) == ([], {})


def test_a_whole_seal_behind_a_link_does_not_verify_and_is_tampered(
    runs: Path, tmp_path: Path
) -> None:
    capsule = _sealed_with_lineage(runs, tmp_path / "w", "c", _edge("real"))
    (capsule / ".seal").rename(tmp_path / "moved-seal")
    (capsule / ".seal").symlink_to(tmp_path / "moved-seal")
    scope = _scope(runs)

    result = scope.verify_capsule("c")

    assert (result["valid"], result["tampered"]) == (False, True)
    with pytest.raises(EvidenceToolError):  # the read tools refuse it outright
        scope.get_capsule_summary("c")


# -- errors never quote capsule files -----------------------------------------


def test_a_verification_error_does_not_quote_the_manifest(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    capsule = sealed(runs, "c")
    (capsule / "capsule.yaml").write_text("host: {build-host-7 hunter2-plain-password\n: [")
    result = _scope(runs).verify_capsule("c")
    assert result["valid"] is False
    assert any("capsule.yaml" in error for error in result["errors"])
    text = json.dumps(result)
    assert "hunter2-plain-password" not in text
    assert "build-host-7" not in text


def test_an_edited_capsule_still_reports_why(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    capsule = sealed(runs, "c")
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["status"] = "failed"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    result = _scope(runs).verify_capsule("c")
    assert result["valid"] is False
    assert any("status" in error for error in result["errors"])
