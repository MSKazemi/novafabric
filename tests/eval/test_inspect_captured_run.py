"""Inspect export of a run NovaFabric captured itself: outcome, model, tokens, scores."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from _captured_openai_run import MODEL, USAGE, capture_run

from novafabric.capture.event_recorder import EventRecorder
from novafabric.eval.inspect_eval_log import export_eval_archive, import_eval_archive
from novafabric.eval.inspect_interop import export_inspect_log
from novafabric.eval.scores import SCORES_FILENAME, Score, ScoreSource, ScoreValueType, append_score

_DIGEST = "sha256:" + "0" * 64


def _capsule(
    root: Path, calls: list[dict[str, Any]], *, status: str = "success", **manifest: Any
) -> Path:
    root.mkdir()
    (root / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": "01MAK9XDKT0RYD8G7SKGQKX5AD",
                "status": status,
                "created_at": "2026-01-01T00:00:00Z",
                "model_call_count": len(calls),
                **manifest,
            }
        ),
        encoding="utf-8",
    )
    (root / "model-calls.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in calls), encoding="utf-8"
    )
    return root


def _call(
    system: str = "openai", model: str = "m", read: int = 10, written: int = 2, **usage: int
) -> dict[str, Any]:
    call: dict[str, Any] = {
        "gen_ai.system": system,
        "gen_ai.request.model": model,
        "gen_ai.usage.input_tokens": read,
        "gen_ai.usage.output_tokens": written,
    }
    if usage:
        call["nova.usage"] = {"input_tokens": read, "output_tokens": written, **usage}
    return call


def _score(name: str, value: bool | float | str, kind: ScoreValueType) -> Score:
    return Score(
        subject=_DIGEST,
        subject_kind="capsule",
        name=name,
        value=value,
        value_type=kind,
        source=ScoreSource.CODE,
        evaluator_id="test",
        eval_card_digest=_DIGEST,
    )


def test_a_captured_run_is_one_sample_with_its_model_and_tokens(tmp_path: Path) -> None:
    capsule = capture_run(tmp_path / "run", [USAGE, USAGE])
    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    expected = {
        MODEL: {
            "input_tokens": 14,  # Inspect counts cached tokens beside the input
            "output_tokens": 6,
            "total_tokens": 28,
            "input_tokens_cache_read": 8,
        }
    }
    assert (log["status"], log["eval"]["model"], log["error"]) == ("success", MODEL, None)
    assert log["stats"]["model_usage"] == sample["model_usage"] == expected
    assert log["eval"]["metadata"]["dev.novafabric.token_usage"] == "recorded"
    assert (log["results"]["total_samples"], log["results"]["completed_samples"]) == (1, 1)
    text = json.dumps(log)
    assert "PROMPT-TEXT" not in text and "ANSWER-TEXT" not in text


def test_a_failed_run_is_exported_as_an_error_without_its_text(tmp_path: Path) -> None:
    capsule = capture_run(tmp_path / "run", [USAGE], fail=True)
    out = tmp_path / "out.eval"
    assert export_eval_archive(capsule, out) is False
    with zipfile.ZipFile(out) as zf:
        header = json.loads(zf.read("header.json"))
        (summary,) = json.loads(zf.read("summaries.json"))
        text = "".join(zf.read(n).decode() for n in zf.namelist())
    assert header["status"] == "error"
    assert "NonZeroExit, exit code 1" in header["error"]["message"]
    assert summary["error"] == header["error"]["message"]
    assert header["results"]["total_samples"] == 1
    assert header["results"]["completed_samples"] == 0
    assert "ERROR-TEXT" not in text


def test_usage_the_provider_did_not_report_is_unknown_not_zero(tmp_path: Path) -> None:
    capsule = capture_run(tmp_path / "run", [USAGE, None])
    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    assert log["stats"]["model_usage"] == sample["model_usage"] == {}
    assert log["eval"]["metadata"]["dev.novafabric.token_usage"] == "unknown"
    assert sample["metadata"]["dev.novafabric.unknown_usage"] == {
        MODEL: {"calls": 2, "calls_without_usage": 1}
    }


def test_only_the_model_with_a_gap_loses_its_usage(tmp_path: Path) -> None:
    calls = [_call(model="a"), _call(model="b", read=0, written=0)]
    log = export_inspect_log(_capsule(tmp_path / "c", calls))
    assert set(log["stats"]["model_usage"]) == {"a"}
    assert log["eval"]["model"] == "novafabric/multiple"
    assert log["eval"]["metadata"]["dev.novafabric.token_usage"] == "partly-unknown"


def test_a_call_that_cannot_be_read_makes_every_total_unknown(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "c", [_call()], model_call_count=2)
    (sample,) = export_inspect_log(capsule)["samples"]
    assert sample["model_usage"] == {}
    assert sample["metadata"]["dev.novafabric.unknown_usage"]["novafabric/unknown"] == {
        "calls": 1,
        "calls_without_usage": 1,
    }


def _token_usage(log: dict[str, Any]) -> str:
    state = log["eval"]["metadata"]["dev.novafabric.token_usage"]
    assert isinstance(state, str)
    return state


@pytest.mark.parametrize("calls", [[_call()], []], ids=["one-recorded", "none-recorded"])
def test_a_call_capture_lost_makes_usage_unknown(
    tmp_path: Path, calls: list[dict[str, Any]]
) -> None:
    capsule = _capsule(tmp_path / "c", calls)
    recorder = EventRecorder(capsule_dir=capsule, run_id="r", capsule_id="r")
    recorder.note_drop("model-calls.jsonl")
    recorder.finalize_health()
    assert (capsule / "capture-health.json").is_file()

    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    assert _token_usage(log) == "unknown"
    assert log["stats"]["model_usage"] == sample["model_usage"] == {}
    unknown = sample["metadata"]["dev.novafabric.unknown_usage"]
    assert unknown["novafabric/unknown"] == {"calls": 1, "calls_without_usage": 1}


@pytest.mark.parametrize("calls", [[_call()], []], ids=["one-recorded", "none-recorded"])
@pytest.mark.parametrize("report", ["{torn", '{"dropped_events": {"model-calls.jsonl": "1"}}', None])
def test_a_damaged_or_removed_loss_report_is_unknown_not_zero(
    tmp_path: Path, calls: list[dict[str, Any]], report: str | None
) -> None:
    listed = {"evidence_digests": {"capture-health.json": {"sha256": _DIGEST, "size_bytes": 1}}}
    capsule = _capsule(tmp_path / "c", calls, **listed)
    if report is not None:
        (capsule / "capture-health.json").write_text(report, encoding="utf-8")
    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    assert _token_usage(log) == "unknown"
    assert log["stats"]["model_usage"] == {}
    assert sample["metadata"]["dev.novafabric.lost_model_calls"] == "unknown"


def test_a_loss_in_another_stream_leaves_the_token_usage_recorded(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "c", [_call()])
    (capsule / "capture-health.json").write_text(
        json.dumps({"dropped_events": {"tool-calls.jsonl": 3}}), encoding="utf-8"
    )
    log = export_inspect_log(capsule)
    assert _token_usage(log) == "recorded"
    assert "dev.novafabric.lost_model_calls" not in log["samples"][0]["metadata"]


@pytest.mark.parametrize(
    ("system", "expected"),
    [
        ("openai", {"input_tokens": 6, "total_tokens": 12, "input_tokens_cache_read": 4}),
        ("anthropic", {"input_tokens": 10, "total_tokens": 16, "input_tokens_cache_read": 4}),
        ("someone-else", {"input_tokens": 10, "total_tokens": 12}),
    ],
)
def test_cached_tokens_follow_the_providers_own_counting(
    tmp_path: Path, system: str, expected: dict[str, int]
) -> None:
    log = export_inspect_log(_capsule(tmp_path / "c", [_call(system, cached_tokens=4)]))
    assert log["stats"]["model_usage"]["m"] == {"output_tokens": 2, **expected}


@pytest.mark.parametrize(
    ("status", "expected"),
    [("failure", "error"), ("aborted", "cancelled"), ("partial", "started")],
)
def test_a_run_that_did_not_succeed_is_never_exported_as_a_success(
    tmp_path: Path, status: str, expected: str
) -> None:
    log = export_inspect_log(_capsule(tmp_path / "c", [], status=status))
    assert log["status"] == expected
    assert log["results"]["completed_samples"] == 0
    assert f"run {status}" in log["samples"][0]["error"]["message"]
    assert (log["error"] is not None) is (expected == "error")


def test_run_level_scores_are_on_the_sample_and_none_replaces_another(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "c", [_call()])
    for score in (
        _score("exact", True, ScoreValueType.BOOLEAN),
        _score("exact", False, ScoreValueType.BOOLEAN),
        _score("verdict", "good", ScoreValueType.CATEGORICAL),
    ):
        append_score(capsule / SCORES_FILENAME, score)
    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    assert {k: v["value"] for k, v in sample["scores"].items()} == {
        "exact": True,
        "exact~2": False,
        "verdict": "good",
    }
    (verdict,) = [e for e in log["results"]["scores"] if e["name"] == "verdict"]
    assert verdict["metrics"] == {}  # Inspect metrics are numbers
    assert verdict["metadata"]["dev.novafabric.value"] == "good"


def test_a_capsule_holding_an_imported_log_exports_the_log_not_its_own_run(
    tmp_path: Path,
) -> None:
    source = tmp_path / "log.eval"
    with zipfile.ZipFile(source, "w") as zf:
        head = {"version": 2, "status": "success", "eval": {"task": "t", "model": "x"}}
        zf.writestr("header.json", json.dumps(head))
        zf.writestr("samples/q1_epoch_1.json", json.dumps({"id": "q1", "epoch": 1}))
    capsule = _capsule(tmp_path / "c", [_call()], status="failure")
    import_eval_archive(source, capsule)
    out = tmp_path / "out.eval"
    export_eval_archive(capsule, out)
    with zipfile.ZipFile(out) as zf:
        header = json.loads(zf.read("header.json"))
        assert [n for n in zf.namelist() if n.startswith("samples/")] == [
            "samples/q1_epoch_1.json"
        ]
    assert (header["status"], header["eval"]["model"]) == ("success", "x")
    assert header["eval"]["metadata"]["dev.novafabric.token_usage"] == "not-exported"


def _feedback(name: str, value: bool | float | str, kind: ScoreValueType, **extra: Any) -> Score:
    """A score as the MLflow feedback import writes it: a claimed human, with a reference."""
    given: dict[str, Any] = {
        "source": ScoreSource.HUMAN,
        "evaluator_id": "mlflow:human:hmac-sha256:k:0",
        "external_ref": f"mlflow:tr-1/{name}",
        **extra,
    }
    return Score(
        subject=_DIGEST,
        subject_kind="capsule",
        name=name,
        value=value,
        value_type=kind,
        eval_card_digest=_DIGEST,
        **given,
    )


def test_an_imported_score_is_not_exported_as_a_plain_human_one(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "run", [_call()])
    for score in (
        _feedback("helpful", True, ScoreValueType.BOOLEAN),
        _feedback("rating", 0.5, ScoreValueType.NUMERIC),
        _feedback("tone", "curt", ScoreValueType.CATEGORICAL),
        _score("exact", 1.0, ScoreValueType.NUMERIC),
    ):
        append_score(capsule / SCORES_FILENAME, score)

    log = export_inspect_log(capsule)

    (sample,) = log["samples"]
    entries = {entry["name"]: entry for entry in log["results"]["scores"]}
    for name in ("helpful", "rating", "tone"):
        for marks in (sample["scores"][name]["metadata"], entries[name]["metadata"]):
            assert marks["dev.novafabric.imported"] is True
            assert marks["dev.novafabric.source"] == "human"
    assert entries["tone"]["metadata"]["dev.novafabric.value"] == "curt"
    for marks in (sample["scores"]["exact"]["metadata"], entries["exact"]["metadata"]):
        assert marks["dev.novafabric.source"] == "code"
        assert "dev.novafabric.imported" not in marks
    notes = "\n".join(log["eval"]["metadata"]["dev.novafabric.export_notes"])
    assert "3 human score(s) were imported from another tool" in notes


def test_native_scores_add_no_note_about_imports(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path / "run", [_call()])
    append_score(capsule / SCORES_FILENAME, _score("exact", 1.0, ScoreValueType.NUMERIC))
    notes = export_inspect_log(capsule)["eval"]["metadata"]["dev.novafabric.export_notes"]
    assert not any("imported" in note for note in notes)


def test_a_proxied_call_an_older_manifest_counted_twice_is_not_a_lost_call(
    tmp_path: Path,
) -> None:
    client = {
        **_call(),
        "model_call_id": "client",
        "gen_ai.response.id": "r1",
        "started_at": "2026-01-01T00:00:01+00:00",
        "finished_at": "2026-01-01T00:00:08+00:00",
    }
    proxy = {
        **client,
        "model_call_id": "proxy",
        "started_at": "2026-01-01T00:00:02+00:00",
        "finished_at": "2026-01-01T00:00:09+00:00",
        "extensions": {"io.novafabric.capture_method": "api-proxy"},
    }
    capsule = _capsule(tmp_path / "c", [client, proxy], model_call_count=2)
    log = export_inspect_log(capsule)
    (sample,) = log["samples"]
    assert log["eval"]["metadata"]["dev.novafabric.token_usage"] == "recorded"
    assert "dev.novafabric.unknown_usage" not in sample["metadata"]
    assert sample["model_usage"]["m"]["total_tokens"] == 12
