"""A command of ours that rewrites a listed file lists it again, if it matched before.

``nova redact`` rewrote files of a never-sealed capsule and left ``evidence_digests``
as it was, so maker-checker verification, which reads the files, failed the capsule
after its own audited redaction.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner, Result

from novafabric.capsule._relist import (
    MAX_SHOWN_SKIPS,
    RelistError,
    explained_by_redaction,
    listed_digests,
    matching_entries,
    relist,
    relist_lock,
    shown_skips,
    stale_entries,
)
from novafabric.capsule_migration._converter import CapsuleMigrator
from novafabric.capture.finalize import evidence_digests
from novafabric.capture.secrets import recompute_chain_hash
from novafabric.cli.main import app
from novafabric.eval.score_store import ScoreTurnBusyError, score_turn
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, append_score
from novafabric.evidence.c2pa_exporter import C2PAManifestExporter, ListedEvidenceError
from novafabric.registry.service import record_asset_consumption

_KEY = "AKIA" "QWERTYUIOPASDFGH"
_PROOF = "redaction-proof.json"


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _list_again(capsule: Path, manifest: dict[str, Any] | None = None) -> None:
    """Write ``capsule.yaml`` listing the files as they are, as finalize does."""
    path = capsule / "capsule.yaml"
    body = manifest or yaml.safe_load(path.read_text())
    body["evidence_digests"] = evidence_digests(capsule)
    path.write_text(yaml.dump(body, allow_unicode=True))


def _capsule(tmp_path: Path, stdout: str = "hello\n", **files: str) -> Path:
    capsule = tmp_path / "caps" / "cap-1"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text(stdout)
    (capsule / "trace.jsonl").write_text('{"span_id": "s1"}\n')
    (capsule / _PROOF).write_text('{"findings": []}')
    for name, text in files.items():
        (capsule / "outputs" / name).write_text(text)
    _list_again(capsule, {"run_id": "cap-1", "status": "success"})
    return capsule


def _redact(capsule: Path, *args: str) -> Result:
    done = CliRunner().invoke(app, ["redact", str(capsule), *args])
    assert done.exit_code == 0, done.output
    return done


@pytest.mark.parametrize("stdout", ["hello\n", f"key={_KEY}\n"], ids=["clean", "finding"])
def test_redact_lists_the_files_it_rewrote(tmp_path: Path, stdout: str) -> None:
    capsule = _capsule(tmp_path, stdout)
    signed = (capsule / "capsule.yaml").read_bytes()

    done = _redact(capsule)

    assert stale_entries(capsule) == ()
    assert _KEY not in (capsule / "outputs" / "stdout.txt").read_text()
    assert (capsule / "capsule.yaml").read_bytes() != signed
    assert "propose the capsule again" in " ".join(done.output.split())


@pytest.mark.parametrize("stdout", ["forged\n", f"key={_KEY} forged\n"])
def test_redact_does_not_list_a_file_that_did_not_match(tmp_path: Path, stdout: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "outputs" / "stdout.txt").write_text(stdout)

    done = _redact(capsule)

    assert stale_entries(capsule) == ("outputs/stdout.txt",)
    assert "were not listed again" in " ".join(done.output.split())


def _as_an_older_release_left_it(capsule: Path, **changes: Any) -> None:
    """Redact, then put the entries back as they were before the redaction."""
    before = (capsule / "capsule.yaml").read_text()
    _redact(capsule, *changes.get("args", ()))
    (capsule / "capsule.yaml").write_text(before)


@pytest.mark.parametrize("stdout", ["hello\n", f"key={_KEY}\n"], ids=["clean", "finding"])
def test_running_redact_again_recovers_an_older_redaction(tmp_path: Path, stdout: str) -> None:
    capsule = _capsule(tmp_path, stdout)
    _as_an_older_release_left_it(capsule)
    assert _PROOF in stale_entries(capsule)

    _redact(capsule)

    assert stale_entries(capsule) == ()


def test_a_removed_file_of_an_older_redaction_loses_its_entry(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, **{f"{_KEY}.txt": "data\n"})
    _as_an_older_release_left_it(capsule)

    _redact(capsule)

    assert stale_entries(capsule) == ()
    assert _KEY not in (capsule / "capsule.yaml").read_text()


def test_recovery_does_not_bless_a_file_changed_before_the_older_redaction(
    tmp_path: Path,
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "outputs" / "stdout.txt").write_text("forged\n")
    _as_an_older_release_left_it(capsule)

    _redact(capsule)

    assert set(stale_entries(capsule)) == {"outputs/stdout.txt", _PROOF}


def test_two_older_redactions_are_not_accounted_for(tmp_path: Path) -> None:
    """The proof records the last one only, so the first change cannot be shown."""
    capsule = _capsule(tmp_path, f"key={_KEY}\n")
    before = (capsule / "capsule.yaml").read_text()
    _redact(capsule)
    _redact(capsule)
    (capsule / "capsule.yaml").write_text(before)

    _redact(capsule)

    assert set(stale_entries(capsule)) == {"outputs/stdout.txt", _PROOF}


def test_only_unsafe_skips_added_to_the_listed_proof_is_accounted_for(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    proof = recompute_chain_hash({"findings": [], "targets": [], "residual_check": {}})
    (capsule / _PROOF).write_text(json.dumps(proof, indent=2))
    _list_again(capsule)
    marked = recompute_chain_hash({**proof, "unsafe_skips": [{"finding_id": "f"}]})
    (capsule / _PROOF).write_text(json.dumps(marked, indent=2))

    assert set(explained_by_redaction(capsule, marked)) == {_PROOF}


@pytest.mark.parametrize(
    "proof",
    [
        {},
        {"targets": "not a list"},
        {"targets": []},
        {"targets": [], "residual_check": {}, "unsafe_skips": [float("nan")]},
    ],
)
def test_a_proof_that_shows_nothing_accounts_for_nothing(
    tmp_path: Path, proof: dict[str, Any]
) -> None:
    capsule = _capsule(tmp_path)
    (capsule / _PROOF).write_text('{"edited": true}')

    assert explained_by_redaction(capsule, proof) == {}


def test_a_mark_lists_the_proof_again(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, f"key={_KEY}\n")
    _redact(capsule)
    finding = json.loads((capsule / _PROOF).read_text())["findings"][0]["finding_id"]

    _redact(capsule, "--mark-unsafe-skip", finding, "--rationale", "a test value")

    assert stale_entries(capsule) == ()


def test_relist_leaves_every_other_byte_of_the_manifest(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    path = capsule / "capsule.yaml"
    path.write_text("# kept\n" + path.read_text() + "zz_after: 'quoted'\n")
    before = matching_entries(capsule)
    (capsule / "trace.jsonl").write_text("new\n")

    assert relist(capsule, before) == ("trace.jsonl",)

    text = path.read_text()
    assert text.startswith("# kept\n") and text.endswith("zz_after: 'quoted'\n")
    assert yaml.safe_load(text)["evidence_digests"]["trace.jsonl"]["sha256"] == _sha(b"new\n")


def test_relist_refuses_a_layout_it_cannot_edit(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    path = capsule / "capsule.yaml"
    path.write_text(json.dumps(yaml.safe_load(path.read_text())))
    before = matching_entries(capsule)
    (capsule / "trace.jsonl").write_text("new\n")

    with pytest.raises(RelistError):
        relist(capsule, before)


def test_nothing_is_added_to_a_capsule_that_lists_no_files(tmp_path: Path) -> None:
    capsule = tmp_path / "bare"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: bare\n")
    (capsule / "a.txt").write_text("a")

    assert relist(capsule, {}, created=["a.txt"]) == ()
    assert (capsule / "capsule.yaml").read_text() == "run_id: bare\n"


def test_an_appended_asset_record_is_listed_only_over_a_matching_file(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "assets.jsonl").write_text("")
    _list_again(capsule)
    record_asset_consumption("agent/x@1", "approved", capsule)
    assert stale_entries(capsule) == ()

    (capsule / "assets.jsonl").write_text("forged\n")
    record_asset_consumption("agent/y@1", "approved", capsule)
    assert stale_entries(capsule) == ("assets.jsonl",)


@pytest.mark.parametrize("name", ["c2pa-manifest.json", "outputs/stdout.txt"])
def test_a_c2pa_export_does_not_replace_a_listed_file(tmp_path: Path, name: str) -> None:
    capsule = _capsule(tmp_path)
    (capsule / "c2pa-manifest.json").write_text("{}")
    _list_again(capsule)
    before = (capsule / name).read_bytes()

    with pytest.raises(ListedEvidenceError):
        C2PAManifestExporter().export(capsule, capsule / name)

    assert (capsule / name).read_bytes() == before


def test_a_migrated_copy_lists_the_files_the_migration_rewrote(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["schema_version"] = "0.1.0"
    (capsule / "trace.jsonl").write_text('{"schema_version": "0.1.0"}\n')
    _list_again(capsule, manifest)
    copy = tmp_path / "copy"

    CapsuleMigrator().migrate(capsule, copy)

    assert stale_entries(copy) == ()
    assert "lineage.jsonl" in yaml.safe_load((copy / "capsule.yaml").read_text())[
        "evidence_digests"
    ]


_HAND_SKIP = {
    "finding_id": "by-hand",
    "rule_id": "aws-access-key-id",
    "rationale": f"added by hand {_KEY}",
    "decided_by": "nobody",
    "decided_at": "2026-01-01T00:00:00Z",
}


def test_redact_names_what_it_accepts_on_the_proofs_word_and_prints_its_skips(
    tmp_path: Path,
) -> None:
    """The proof is not signed: a mark added by hand cannot be told from ours."""
    capsule = _capsule(tmp_path)
    proof = recompute_chain_hash({"findings": [], "targets": [], "residual_check": {}})
    (capsule / _PROOF).write_text(json.dumps(proof, indent=2))
    _list_again(capsule)
    marked = recompute_chain_hash({**proof, "unsafe_skips": [_HAND_SKIP]})
    (capsule / _PROOF).write_text(json.dumps(marked, indent=2))

    said = " ".join(_redact(capsule).output.split())

    assert "accepted on the word of the earlier redaction proof" in said
    assert _PROOF in said and "unsafe_skips in that proof: 1" in said
    assert "by-hand" in said and "added by hand" in said
    assert _KEY not in said


def test_redact_of_matching_files_accepts_nothing_on_a_proofs_word(tmp_path: Path) -> None:
    said = _redact(_capsule(tmp_path)).output
    assert "accepted on the word" not in said


@pytest.mark.parametrize(
    "skips", [None, "not a list", [None, 3], [{"rationale": "x" * 500}], [{}] * 150]
)
def test_shown_skips_are_bounded_whatever_the_proof_holds(skips: Any) -> None:
    result = shown_skips({"unsafe_skips": skips})
    assert len(result) <= MAX_SHOWN_SKIPS
    assert all(len(value) <= 200 for skip in result for value in skip.values())


def test_writers_of_one_listed_file_take_turns(tmp_path: Path) -> None:
    """Unlocked, one checked the file between another's append and its new entry."""
    for number in range(20):
        capsule = tmp_path / str(number) / "cap"
        capsule.mkdir(parents=True)
        (capsule / "assets.jsonl").write_text("")
        _list_again(capsule, {"run_id": "cap"})
        start = threading.Barrier(4)

        def record(ref: str, capsule: Path = capsule, start: threading.Barrier = start) -> None:
            start.wait()
            record_asset_consumption(ref, "approved", capsule)

        writers = [
            threading.Thread(target=record, args=(f"agent/{i}@1",)) for i in range(4)
        ]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()

        assert stale_entries(capsule) == ()


def _score() -> Score:
    return Score(
        subject="sha256:" + "a" * 64,
        name="quality",
        value=1.0,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ev",
        eval_card_digest="sha256:" + "c" * 64,
    )


def _scored_capsule(tmp_path: Path) -> Path:
    capsule = _capsule(tmp_path)
    (capsule / "scores.jsonl").write_text("")
    _list_again(capsule)
    assert "scores.jsonl" in listed_digests(capsule)
    return capsule


@pytest.mark.parametrize("outer", [score_turn, relist_lock], ids=["turn", "relist"])
def test_an_append_under_a_lock_does_not_wait_for_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outer: Any,
) -> None:
    """The score turn and the relist lock are one lock on the capsule directory."""
    pytest.importorskip("fcntl")
    monkeypatch.setattr("novafabric.capsule._relist._LOCK_WAIT_S", 0.2)
    capsule = _scored_capsule(tmp_path)

    with outer(capsule):
        append_score(capsule / "scores.jsonl", _score())
        append_score(capsule / "scores.jsonl", _score())

    assert "lists it again" in caplog.text  # the log is captured
    assert "writing unlocked" not in caplog.text
    assert stale_entries(capsule) == ()
    assert len((capsule / "scores.jsonl").read_text().splitlines()) == 2


def test_the_capsule_lock_is_re_entered_by_its_own_thread_only(tmp_path: Path) -> None:
    pytest.importorskip("fcntl")
    capsule = _scored_capsule(tmp_path)

    def other_thread_gets_a_turn() -> bool:
        got: list[bool] = []

        def take() -> None:
            try:
                with score_turn(capsule, wait_s=0.1):
                    got.append(True)
            except ScoreTurnBusyError:
                got.append(False)

        writer = threading.Thread(target=take)
        writer.start()
        writer.join()
        return got == [True]

    with relist_lock(capsule):
        with score_turn(capsule, wait_s=0.1):
            assert not other_thread_gets_a_turn()
        # Leaving the inner one does not give up the outer one.
        assert not other_thread_gets_a_turn()
    assert other_thread_gets_a_turn()

    with pytest.raises(RuntimeError), score_turn(capsule), relist_lock(capsule):
        raise RuntimeError("a write failed")
    assert other_thread_gets_a_turn()
