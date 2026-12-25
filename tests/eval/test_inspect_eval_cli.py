"""``nova eval export-inspect -o <name>.eval``: what the archive holds and what it names."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from seal.test_replay_capsule_verifies_when_sealed import sealing  # noqa: F401 -- fixture
from typer.testing import CliRunner, Result

from novafabric.capture.finalize import evidence_digests, seal_capsule
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.eval.inspect_eval_log import (
    EVAL_SOURCE_PATH,
    export_eval_archive,
    import_eval_archive,
)
from novafabric.eval.inspect_interop import export_inspect_log
from novafabric.eval.score_store import score_target
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, ScoreValueType, append_score

runner = CliRunner()

_PROMPT = "what is the capital of France"
_ERROR = "boom in the solver"
_NOTES = "dev.novafabric.export_notes"
_DIGEST = "sha256:" + "0" * 64


def _log(path: Path, *, status: str = "error", created: str | None = "2026-01-01T00:00:00+00:00",
         model: str | None = "mockllm/model", metrics: bool = False) -> Path:
    """A small .eval log: one scored sample, one that died before it was scored."""
    spec: dict[str, Any] = {"task": "demo/task", "run_id": "RUN-1", "dataset": {"name": "demo"}}
    if created:
        spec["created"] = created
    if model:
        spec["model"] = model
    header = {
        "version": 2,
        "status": status,
        "eval": spec,
        "results": {"total_samples": 2, "completed_samples": 1, "scores": []},
    }
    if metrics:
        header["results"]["scores"] = [  # type: ignore[index]
            {"name": "match", "scorer": "match",
             "metrics": {"accuracy": {"name": "accuracy", "value": 1.0}}}
        ]
    scored = {
        "id": "q1",
        "epoch": 1,
        "input": _PROMPT,
        "target": "Paris",
        "messages": [{"role": "user", "content": _PROMPT}],
        "scores": {"match": {"value": "C", "answer": "Paris"}},
    }
    errored = {"id": "q2", "epoch": 1, "input": _PROMPT, "error": {"message": _ERROR}}
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("header.json", json.dumps(header))
        zf.writestr("samples/q1_epoch_1.json", json.dumps(scored))
        zf.writestr("samples/q2_epoch_1.json", json.dumps(errored))
    return path


def _export(capsule: Path, out: Path) -> Result:
    return runner.invoke(app, ["eval", "export-inspect", str(capsule), "-o", str(out)])


def _members(archive: Path) -> dict[str, Any]:
    with zipfile.ZipFile(archive) as zf:
        return {name: json.loads(zf.read(name)) for name in zf.namelist()}


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_an_output_named_eval_is_an_eval_archive(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)
    out = tmp_path / "new" / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code == 0, result.output
    members = _members(out)
    assert {"header.json", "summaries.json", "samples/q1_epoch_1.json"} <= set(members)
    assert members["header.json"]["version"] == 2


def test_what_the_archive_cannot_hold_is_named_in_it_and_to_the_user(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    notes = _members(out)["header.json"]["eval"]["metadata"][_NOTES]
    said = " ".join(notes)
    for expected in ("inputs, targets, messages", "token usage", "answers", "error text",
                     "start and end times"):
        assert expected in said
    for note in notes:
        assert note in _flat(result.stderr)
    assert _PROMPT not in json.dumps(_members(out))
    assert _ERROR not in json.dumps(_members(out))


@pytest.mark.parametrize("metrics", [False, True])
def test_an_exported_archive_imports_again_with_the_same_record(
    tmp_path: Path, metrics: bool
) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    one = import_eval_archive(_log(tmp_path / "in.eval", metrics=metrics), first)
    out = tmp_path / "out.eval"
    assert _export(first, out).exit_code == 0

    two = import_eval_archive(out, second)

    def scores(report: Any) -> list[tuple[str, str, Any]]:
        return [(s.subject, s.name, s.value) for s in report.result.scores]

    assert scores(two) == scores(one)
    assert two.result.provenance == one.result.provenance
    assert two.sample_count == one.sample_count == 2
    # The export's own averages are marked, and are not read back as the log's scores.
    assert "computed by NovaFabric" in " ".join(
        _members(out)["header.json"]["eval"]["metadata"][_NOTES]
    )


def test_the_json_export_of_an_eval_import_is_not_a_success(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)

    log = export_inspect_log(capsule)

    assert log["status"] == "error"
    assert (log["eval"]["task"], log["eval"]["model"]) == ("demo/task", "mockllm/model")
    assert [s["id"] for s in log["samples"]] == ["q1"]
    assert (log["results"]["total_samples"], log["results"]["completed_samples"]) == (2, 1)


def test_what_is_not_known_is_marked_and_no_success_is_claimed(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    capsule.mkdir()
    append_score(
        capsule / SCORES_FILENAME,
        Score(subject=_DIGEST, name="exact", value=True, value_type=ScoreValueType.BOOLEAN,
              source=ScoreSource.CODE, evaluator_id="test", eval_card_digest=_DIGEST),
    )
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code == 0, result.output
    header = _members(out)["header.json"]
    assert header["status"] == "started"
    assert header["eval"]["model"] == "novafabric/unknown"
    said = " ".join(header["eval"]["metadata"][_NOTES])
    for expected in ("status is unknown", "model name is unknown", "creation time is unknown",
                     "placeholder", "numbered"):
        assert expected in said


def test_a_preserved_archive_is_given_back_and_said_to_hold_the_content(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    source = _log(tmp_path / "in.eval")
    import_eval_archive(source, capsule, include_content=True)
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code == 0, result.output
    assert out.read_bytes() == source.read_bytes()
    assert "byte for byte" in _flat(result.output)
    assert "prompts and responses" in _flat(result.output)


@pytest.mark.parametrize("link", [False, True])
def test_an_existing_eval_output_is_left_alone(tmp_path: Path, link: bool) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)
    out = tmp_path / "out.eval"
    if link:
        out.symlink_to(tmp_path / "nowhere")
    else:
        out.write_bytes(b"the original log")

    result = _export(capsule, out)

    assert result.exit_code == 2
    assert "already exists" in _flat(result.stderr)
    assert out.is_symlink() if link else out.read_bytes() == b"the original log"
    assert not (tmp_path / "nowhere").exists()


def test_a_changed_preserved_archive_writes_nothing(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule, include_content=True)
    (capsule / EVAL_SOURCE_PATH).write_bytes(b"tampered")
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code == 2
    assert "does not match the import ledger" in _flat(result.stderr)
    assert not out.exists()


def test_a_damaged_import_ledger_writes_nothing(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)
    (capsule / "extensions" / "org.inspect" / "eval-import.json").write_text("{", "utf-8")
    for name in ("out.eval", "out.json"):
        result = _export(capsule, tmp_path / name)
        assert result.exit_code == 2, result.output
        assert not (tmp_path / name).exists()


def test_the_written_log_version_is_the_pinned_one(tmp_path: Path) -> None:
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule)
    ledger = capsule / "extensions" / "org.inspect" / "eval-import.json"
    record = json.loads(ledger.read_text("utf-8"))
    record["provenance"]["log_version"] = 99
    ledger.write_text(json.dumps(record), "utf-8")
    out = tmp_path / "out.eval"

    export_eval_archive(capsule, out)

    assert _members(out)["header.json"]["version"] == 2
    assert export_inspect_log(capsule)["version"] == 2


def _captured(tmp_path: Path) -> Path:
    orchestrator = CaptureOrchestrator(base_dir=tmp_path / "runs")
    return orchestrator.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir


@pytest.mark.usefixtures("sealing")
def test_a_broken_seal_stops_the_export(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    with (capsule / "capsule.yaml").open("a", encoding="utf-8") as handle:
        handle.write("tampered: true\n")
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code != 0
    assert not out.exists()


def _sealed_import(tmp_path: Path) -> Path:
    """An imported capsule that kept its source, sealed afterwards."""
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval"), capsule, include_content=True)
    manifest = {"run_id": "01MAK9XDKT0RYD8G7SKGQKX5AD", "status": "success"}
    manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    assert seal_capsule(capsule, manifest) is None
    return capsule


@pytest.mark.usefixtures("sealing")
def test_a_sealed_preserved_archive_that_was_replaced_is_refused(tmp_path: Path) -> None:
    """The ledger agrees with the new bytes, so only the seal can tell."""
    capsule = _sealed_import(tmp_path)
    other = _log(tmp_path / "other.eval", status="success").read_bytes()
    (capsule / EVAL_SOURCE_PATH).write_bytes(other)
    ledger = capsule / "extensions" / "org.inspect" / "eval-import.json"
    record = json.loads(ledger.read_text("utf-8"))
    record["source_sha256"] = "sha256:" + hashlib.sha256(other).hexdigest()
    ledger.write_text(json.dumps(record), "utf-8")
    out = tmp_path / "out.eval"

    result = _export(capsule, out)

    assert result.exit_code != 0
    assert not out.exists()


@pytest.mark.usefixtures("sealing")
def test_a_score_added_after_sealing_is_not_left_out_by_the_original_bytes(
    tmp_path: Path,
) -> None:
    """A sealed capsule takes later scores in the score store, not in scores.jsonl."""
    capsule = _sealed_import(tmp_path)
    target = score_target(capsule)
    assert target.key is not None
    target.store.append(
        target.key,
        Score(subject=_DIGEST, subject_kind="capsule", name="late", value=1.0,
              value_type=ScoreValueType.NUMERIC, source=ScoreSource.CODE,
              evaluator_id="test", eval_card_digest=_DIGEST),
    )
    out = tmp_path / "out.eval"

    assert export_eval_archive(capsule, out) is False
    assert "late" in [s["name"] for s in _members(out)["header.json"]["results"]["scores"]]


def test_the_logs_own_metrics_come_before_the_computed_ones(tmp_path: Path) -> None:
    """Inspect's viewer shows the first metric as the run's score: a count must not be it."""
    capsule = tmp_path / "c"
    import_eval_archive(_log(tmp_path / "in.eval", metrics=True), capsule)
    out = tmp_path / "out.eval"

    assert _export(capsule, out).exit_code == 0

    first = _members(out)["header.json"]["results"]["scores"][0]
    assert first["metrics"] == {"accuracy": {"name": "accuracy", "value": 1.0}}
