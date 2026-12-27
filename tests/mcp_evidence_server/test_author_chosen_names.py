"""A capsule's or bundle's author cannot put prose into a tool result through a name."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from novafabric.evidence.bundle import seal_notes_of
from novafabric.mcp.evidence_tools import (
    NOT_IN_FORM,
    REMOVED_SEAL_WITHHELD,
    EvidenceScope,
)

from .conftest import seal, write_bundle, write_capsule

#: Words with spaces: what a name or an id never needs.
PROSE = "ZZMARK words written by the author"
_ENTRY = {"sha256": "sha256:" + "0" * 64}


def _scope(runs: Path) -> EvidenceScope:
    return EvidenceScope.from_paths([runs])


def _assert_no_prose(result: dict[str, Any]) -> None:
    assert "ZZMARK" not in json.dumps(result)


def test_a_signed_run_id_that_is_not_id_shaped_is_withheld_in_place(
    runs: Path, tmp_path: Path
) -> None:
    write_bundle(runs, tmp_path / "work", run_id=PROSE)
    result = _scope(runs).verify_bundle("run.zip")
    assert result["valid"] is True, result["errors"]
    assert result["run_ids"] == [NOT_IN_FORM]
    _assert_no_prose(result)


def test_bundle_errors_name_no_member_or_value_outside_its_form(
    runs: Path, tmp_path: Path
) -> None:
    good = write_bundle(runs, tmp_path / "work")
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(runs / "edited.zip", "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["run_id"] = PROSE
                manifest["attestations"] += [PROSE, {"path": PROSE}, {"path": PROSE}]
                manifest["artifacts"] += [{"path": PROSE + " gone", "sha256": "0"}]
                data = json.dumps(manifest).encode()
            zout.writestr(info, data)
        zout.writestr(PROSE + " extra", b"x")
    result = _scope(runs).verify_bundle("edited.zip")
    assert result["valid"] is False
    assert "artifact missing: <withheld name>" in result["errors"]
    assert "file not in manifest: <withheld name>" in result["errors"]
    assert "unsigned attestation: <withheld name>" in result["errors"]
    _assert_no_prose(result)


def test_seal_notes_repeat_only_names_and_what_novafabric_writes() -> None:
    predicate = {
        "run_id": PROSE,
        "redaction_check": {"check": PROSE, "result": PROSE, "reason": PROSE},
        "not_covered_by_seal": [{"path": PROSE, "bundle_path": "x"}, {"path": "a.txt"}],
        "seal_coverage": PROSE,
    }
    assert seal_notes_of(predicate, quote_free_text=False) == [
        "run <withheld name>: (withheld) (withheld): (withheld)",
        "run <withheld name>: carried, not covered by the seal (1): <withheld name>",
        "run <withheld name>: not exported, not covered by the seal (1): a.txt",
        "run <withheld name>: (withheld)",
    ]
    assert any(PROSE in note for note in seal_notes_of(predicate))


def test_a_planted_link_is_not_named_unless_novafabric_writes_that_name(
    runs: Path, tmp_path: Path
) -> None:
    capsule = write_capsule(runs, "r1")
    seal(capsule, tmp_path / "work")
    (capsule / PROSE).symlink_to(tmp_path)
    result = _scope(runs).verify_capsule("r1")
    assert result["valid"] is False
    assert any(e.startswith("<unnamed file> (symlink) ") for e in result["errors"])
    _assert_no_prose(result)


def test_a_kept_seal_folder_with_a_free_name_is_not_quoted(runs: Path, tmp_path: Path) -> None:
    capsule = write_capsule(runs, "r1")
    seal(capsule, tmp_path / "work")
    (capsule / ".seal").rename(capsule / f".seal.unsealed-{PROSE}")
    result = _scope(runs).verify_capsule("r1")
    assert result["tampered"] is True
    assert REMOVED_SEAL_WITHHELD in result["errors"]
    _assert_no_prose(result)


def test_stream_and_uncovered_file_names_are_withheld_in_place(
    runs: Path, tmp_path: Path
) -> None:
    capsule = write_capsule(runs, "r1")
    (capsule / f"{PROSE}.jsonl").write_text("{")  # a torn stream
    seal(capsule, tmp_path / "work")
    (capsule / f"later {PROSE}").write_text("x")
    result = _scope(runs).verify_capsule("r1")
    assert result["torn_streams"] == [NOT_IN_FORM]
    assert result["not_covered_by_seal"]["names"] == [NOT_IN_FORM]
    _assert_no_prose(result)


def test_evidence_file_names_are_withheld_in_place(runs: Path) -> None:
    write_capsule(runs, "a", evidence_digests={})
    write_capsule(runs, "b", evidence_digests={PROSE: _ENTRY, "ok.jsonl": _ENTRY})
    summary = _scope(runs).get_capsule_summary("b")
    diff = _scope(runs).diff_capsules("a", "b")
    assert summary["evidence_files"]["names"] == [NOT_IN_FORM, "ok.jsonl"]
    assert diff["evidence_files"]["only_b"]["names"] == [NOT_IN_FORM, "ok.jsonl"]
    _assert_no_prose(summary)
    _assert_no_prose(diff)
