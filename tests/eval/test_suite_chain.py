"""Suite -> task -> scorer chain verification (ADR-0154 D4 / NF-230, experimental).

Golden fixtures under tests/fixtures/eval-suite-chain/: ``valid/`` is an intact chain (document,
artifact root whose files hash to the recorded digests, capsule scores that bind); ``invalid/``
holds a document with an altered scorer digest and a task naming an undeclared scorer, and a
capsule whose scores break the binding three different ways.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from novafabric.eval.integrity.suite_chain import (
    HONESTY_LINE,
    MAX_DOCUMENT_BYTES,
    ChainVerdict,
    FindingKind,
    SuiteChainDocumentError,
    SuiteChainReport,
    SuiteProvenance,
    load_suite_provenance,
    provenance_digest,
    verify_suite_chain,
)
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, read_scores

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "eval-suite-chain"
VALID = FIXTURES / "valid"
INVALID = FIXTURES / "invalid"


def _scores(capsule: Path) -> list[Score]:
    return read_scores(capsule / "scores.jsonl", capsule_member=True)


def _doc_dict() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((VALID / "provenance.json").read_text(encoding="utf-8"))
    return loaded


def _kinds(report: SuiteChainReport) -> list[FindingKind]:
    return sorted(f.kind for f in report.findings)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A private copy of the valid artifact root, safe to tamper with."""
    return Path(shutil.copytree(VALID / "root", tmp_path / "root"))


# --------------------------------------------------------------------------- golden fixtures


def test_the_valid_fixture_is_intact() -> None:
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"),
        root=VALID / "root",
        scores=_scores(VALID / "capsule"),
    )
    assert report.findings == [] and report.unchecked == [], report
    assert report.verdict is ChainVerdict.INTACT
    assert (report.tasks, report.scorers) == (2, 2)
    assert report.digests_rehashed == 4
    assert report.scores_walked == 3
    assert report.honesty_line == HONESTY_LINE
    assert report.suite_id == "fixture-suite" and report.suite_version == "1.0.0"


def test_the_invalid_fixture_flags_an_altered_and_a_missing_scorer() -> None:
    report = verify_suite_chain(
        load_suite_provenance(INVALID / "provenance.json"),
        root=VALID / "root",
        scores=_scores(VALID / "capsule"),
    )
    assert report.verdict is ChainVerdict.BROKEN
    assert FindingKind.ALTERED_SCORER in _kinds(report)
    assert FindingKind.MISSING_SCORER in _kinds(report)
    altered = next(f for f in report.findings if f.kind is FindingKind.ALTERED_SCORER)
    assert altered.subject == "exact-match"
    missing = next(f for f in report.findings if f.kind is FindingKind.MISSING_SCORER)
    assert missing.subject == "reading" and "f1" in missing.detail


def test_the_invalid_capsule_breaks_the_score_binding_three_ways() -> None:
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"),
        root=VALID / "root",
        scores=_scores(INVALID / "capsule"),
    )
    assert report.verdict is ChainVerdict.BROKEN
    by_subject = {f.subject: f for f in report.findings}
    assert by_subject["01J8AY7M7QM4YZ2K7N9DPBSC11"].kind is FindingKind.CALIBRATION_MISMATCH
    assert by_subject["01J8AY7M7QM4YZ2K7N9DPBSC12"].kind is FindingKind.UNBOUND_SCORE
    assert by_subject["01J8AY7M7QM4YZ2K7N9DPBSC13"].kind is FindingKind.SCORE_KIND_MISMATCH
    # The evaluator of an unbound score is not echoed (for a human score it is a person).
    assert "bleu" not in by_subject["01J8AY7M7QM4YZ2K7N9DPBSC12"].detail


def test_the_provenance_digest_is_canonical() -> None:
    a = load_suite_provenance(VALID / "provenance.json")
    reordered = json.loads(json.dumps(_doc_dict(), sort_keys=True))
    b = SuiteProvenance.model_validate(reordered)
    assert provenance_digest(a) == provenance_digest(b)
    assert provenance_digest(a).startswith("sha256:") and len(provenance_digest(a)) == 71
    assert provenance_digest(a) != provenance_digest(
        load_suite_provenance(INVALID / "provenance.json")
    )


# --------------------------------------------------------------------------- never "intact" unchecked


def test_without_a_root_the_chain_is_incomplete_not_intact() -> None:
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), scores=_scores(VALID / "capsule")
    )
    assert report.verdict is ChainVerdict.INCOMPLETE
    assert report.digests_rehashed == 0
    assert any("no artifact root" in item for item in report.unchecked)


def test_without_scores_the_chain_is_incomplete_not_intact() -> None:
    report = verify_suite_chain(load_suite_provenance(VALID / "provenance.json"), root=VALID / "root")
    assert report.verdict is ChainVerdict.INCOMPLETE
    assert any("no capsule" in item for item in report.unchecked)


def test_a_capsule_with_no_scores_is_incomplete() -> None:
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=VALID / "root", scores=[]
    )
    assert report.verdict is ChainVerdict.INCOMPLETE
    assert any("no scores" in item for item in report.unchecked)


def test_an_entry_without_a_ref_is_left_unchecked() -> None:
    raw = _doc_dict()
    del raw["scorers"][0]["ref"]
    report = verify_suite_chain(
        SuiteProvenance.model_validate(raw), root=VALID / "root", scores=_scores(VALID / "capsule")
    )
    assert report.verdict is ChainVerdict.INCOMPLETE
    assert report.digests_rehashed == 3
    assert any("scorer exact-match has no ref" in item for item in report.unchecked)


def test_a_broken_link_wins_over_an_unchecked_one() -> None:
    report = verify_suite_chain(load_suite_provenance(INVALID / "provenance.json"))
    assert report.verdict is ChainVerdict.BROKEN  # missing scorer, found without a root
    assert report.unchecked


# --------------------------------------------------------------------------- artifacts


def test_an_altered_task_is_flagged(root: Path) -> None:
    (root / "tasks" / "arith.jsonl").write_text('{"id": "arith-1", "expected": "5"}\n')
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert _kinds(report) == [FindingKind.ALTERED_TASK]
    assert report.findings[0].subject == "arith"


def test_a_missing_scorer_artifact_is_flagged(root: Path) -> None:
    (root / "scorers" / "judge_rubric.md").unlink()
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert _kinds(report) == [FindingKind.MISSING_ARTIFACT]
    assert report.findings[0].subject == "judge-rubric"


def test_a_symlinked_artifact_is_refused_even_when_its_bytes_match(root: Path) -> None:
    target = root / "scorers" / "exact_match.py"
    real = root.parent / "exact_match.py"
    target.rename(real)
    target.symlink_to(real)
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert _kinds(report) == [FindingKind.ARTIFACT_REFUSED]


def test_a_symlinked_directory_on_the_way_is_refused(root: Path) -> None:
    real = root.parent / "real-scorers"
    (root / "scorers").rename(real)
    (root / "scorers").symlink_to(real, target_is_directory=True)
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert {f.kind for f in report.findings} == {FindingKind.ARTIFACT_REFUSED}
    assert {f.subject for f in report.findings} == {"exact-match", "judge-rubric"}


@pytest.mark.parametrize("ref", ["../outside.txt", "/etc/hostname", "tasks/../../outside.txt"])
def test_a_ref_outside_the_root_is_refused(root: Path, ref: str) -> None:
    (root.parent / "outside.txt").write_text("x")
    raw = _doc_dict()
    raw["tasks"][0]["ref"] = ref
    report = verify_suite_chain(
        SuiteProvenance.model_validate(raw), root=root, scores=_scores(VALID / "capsule")
    )
    assert _kinds(report) == [FindingKind.ARTIFACT_REFUSED]
    assert report.findings[0].subject == "arith"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_a_fifo_artifact_is_refused_without_hanging(root: Path) -> None:
    fifo = root / "tasks" / "reading.jsonl"
    fifo.unlink()
    os.mkfifo(fifo)
    report = verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert _kinds(report) == [FindingKind.ARTIFACT_REFUSED]


def test_verifying_writes_nothing(root: Path) -> None:
    def snapshot() -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    before = snapshot()
    verify_suite_chain(
        load_suite_provenance(VALID / "provenance.json"), root=root,
        scores=_scores(VALID / "capsule"),
    )
    assert snapshot() == before


# --------------------------------------------------------------------------- structure


def test_a_judge_without_a_calibration_card_is_flagged() -> None:
    raw = _doc_dict()
    del raw["scorers"][1]["calibration_card_digest"]
    report = verify_suite_chain(SuiteProvenance.model_validate(raw), root=VALID / "root")
    assert FindingKind.JUDGE_WITHOUT_CALIBRATION in _kinds(report)


def test_duplicate_ids_are_flagged() -> None:
    raw = _doc_dict()
    raw["tasks"][1]["task_id"] = "arith"
    raw["scorers"].append(dict(raw["scorers"][0]))
    report = verify_suite_chain(SuiteProvenance.model_validate(raw))
    dups = {f.subject for f in report.findings if f.kind is FindingKind.DUPLICATE_ID}
    assert dups == {"arith", "exact-match"}


def test_an_unused_scorer_is_a_note_not_a_break() -> None:
    raw = _doc_dict()
    raw["tasks"][0]["scorers"] = ["exact-match"]
    report = verify_suite_chain(SuiteProvenance.model_validate(raw), root=VALID / "root")
    assert report.findings == []
    assert report.notes == ["scorer judge-rubric is declared but no task uses it"]


def test_imported_human_scores_are_named_in_a_note() -> None:
    doc = _doc_dict()
    doc["scorers"].append(
        {**doc["scorers"][0], "scorer_id": "people", "scorer_kind": "human"}
    )
    doc["tasks"][0]["scorers"].append("people")
    score = Score(
        subject="sha256:" + "a" * 64,
        name="helpful",
        value=True,
        value_type=ScoreValueType.BOOLEAN,
        source=ScoreSource.HUMAN,
        evaluator_id="people",
        eval_card_digest="sha256:" + "c" * 64,
    )
    imported = score.model_copy(update={"external_ref": "langfuse:s1"})
    suite = SuiteProvenance.model_validate(doc)

    note = (
        "1 human score(s) were imported from another tool; nothing shows that a person gave them"
    )
    assert note in verify_suite_chain(suite, scores=[score, imported]).notes
    assert note not in verify_suite_chain(suite, scores=[score]).notes


def test_a_score_from_a_scorer_no_task_uses_cannot_be_walked() -> None:
    raw = _doc_dict()
    raw["tasks"][0]["scorers"] = ["exact-match"]
    report = verify_suite_chain(
        SuiteProvenance.model_validate(raw), root=VALID / "root", scores=_scores(VALID / "capsule")
    )
    assert _kinds(report) == [FindingKind.UNWALKABLE_SCORE]
    assert report.findings[0].subject == "01J8AY7M7QM4YZ2K7N9DPBSC02"


# --------------------------------------------------------------------------- document input


def _write(tmp_path: Path, content: str | bytes) -> Path:
    path = tmp_path / "suite.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d["scorers"][0].update(scorer_digest="sha256:" + "A" * 64), "scorer_digest"),
        (lambda d: d["scorers"][0].update(scorer_kind="oracle"), "scorer_kind"),
        (lambda d: d.update(extra_field=1), "extra_field"),
        (lambda d: d.update(tasks=[]), "tasks"),
        (lambda d: d.update(suite_id="evil\x1b[2J"), "suite_id"),
        (lambda d: d["tasks"][0].pop("task_digest"), "task_digest"),
        (lambda d: d["tasks"][0].update(scorers=[]), "scorers"),
    ],
)
def test_an_invalid_document_is_refused(tmp_path: Path, mutate: Any, needle: str) -> None:
    raw = _doc_dict()
    mutate(raw)
    path = _write(tmp_path, json.dumps(raw))
    with pytest.raises(SuiteChainDocumentError, match=needle) as info:
        load_suite_provenance(path)
    assert "AAAA" not in str(info.value)  # input values are not echoed


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        ("{not json", "not JSON"),
        ("[1, 2]", "not a JSON object"),
        (b"\xff\xfe{}", "not UTF-8"),
        ('{"suite_id": "a", "suite_id": "b"}', "duplicate key"),
    ],
)
def test_an_unreadable_document_is_refused(
    tmp_path: Path, content: str | bytes, needle: str
) -> None:
    with pytest.raises(SuiteChainDocumentError, match=needle):
        load_suite_provenance(_write(tmp_path, content))


@pytest.mark.parametrize("opener", ["[", '{"a":'])
def test_a_deeply_nested_document_is_refused_not_a_crash(tmp_path: Path, opener: str) -> None:
    """json.loads raised RecursionError, which escaped load_suite_provenance."""
    closer = "]" if opener == "[" else "}"
    depth = 100_000  # well under the 1 MiB cap
    path = _write(tmp_path, opener * depth + "1" + closer * depth)
    assert path.stat().st_size <= MAX_DOCUMENT_BYTES
    with pytest.raises(SuiteChainDocumentError, match="nested too deeply"):
        load_suite_provenance(path)


def test_an_oversize_document_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, b" " * (MAX_DOCUMENT_BYTES + 1))
    with pytest.raises(SuiteChainDocumentError, match="larger than"):
        load_suite_provenance(path)


def test_a_missing_document_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SuiteChainDocumentError, match="cannot open"):
        load_suite_provenance(tmp_path / "absent.json")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_a_fifo_document_is_refused_without_hanging(tmp_path: Path) -> None:
    fifo = tmp_path / "suite.json"
    os.mkfifo(fifo)
    with pytest.raises(SuiteChainDocumentError, match="not a regular file"):
        load_suite_provenance(fifo)
