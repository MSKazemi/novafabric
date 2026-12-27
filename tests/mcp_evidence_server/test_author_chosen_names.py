"""A capsule's or bundle's author cannot put prose into a tool result through a name."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from novafabric.evidence.bundle import seal_notes_of
from novafabric.mcp import evidence_tools
from novafabric.mcp.evidence_tools import (
    NOT_IN_FORM,
    REMOVED_SEAL_WITHHELD,
    EvidenceScope,
)
from novafabric.trust.novaseal._quoted import ID_FORM, is_name_path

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


@pytest.mark.parametrize(
    "name",
    [
        "r\u00e9sum\u00e9.txt",
        "re\u0301sume\u0301.txt",  # the decomposed spelling, as macOS writes it
        "\u62a5\u544a/\u7ed3\u679c.json",
        "\u062f\u0627\u062f\u0647-\u06f1.csv",
        ".seal/manifest.dsse",
        "/abs/model-calls.jsonl",
        "run-capsule/",
    ],
)
def test_a_name_in_any_script_is_shown(name: str) -> None:
    assert is_name_path(name)


@pytest.mark.parametrize(
    "char",
    [
        " ", "\t", "\n", "\x00", "\x1b", "\u00a0", "\u3000", "\u2028",  # blank or control
        "\u202e", "\u2066", "\u200e",  # bidi
        "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\U000e0041",  # format
        "\u034f", "\u115f", "\u3164", "\uffa0", "\ufe0f", "\U000e0100",  # unseen letter or mark
        "\u2800", "\udcff", "(", ":", "\uff0c",
    ],
    ids=lambda c: f"U+{ord(c):04X}",
)
def test_a_name_with_a_blank_unseen_or_other_character_is_not(char: str) -> None:
    assert not is_name_path(f"a{char}b.txt")


def test_a_run_id_keeps_the_id_form_that_a_file_name_need_not(
    runs: Path, tmp_path: Path
) -> None:
    assert ID_FORM.pattern == evidence_tools._TOKEN.pattern
    write_bundle(runs, tmp_path / "work", run_id="r\u00e9sum\u00e9")
    result = _scope(runs).verify_bundle("run.zip")
    assert result["run_ids"] == [NOT_IN_FORM]
    note = seal_notes_of(
        {"run_id": "r\u00e9sum\u00e9", "not_covered_by_seal": [{"path": "r\u00e9sum\u00e9.txt"}]},
        quote_free_text=False,
    )
    assert note == [
        "run <withheld name>: not exported, not covered by the seal (1): r\u00e9sum\u00e9.txt"
    ]


def test_a_planted_link_with_a_free_name_is_not_named(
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
