"""Reports over imported MLflow feedback say what a single number hides (synthetic data only)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.content_digest import digest_key_path
from novafabric.cli.main import app
from novafabric.eval.scores import Score, append_score, read_scores
from novafabric.interop.mlflow_feedback import import_feedback, reviewer_role_matches

TRACE = "tr-" + "a" * 32
REVIEWERS = ("first@example.invalid", "second@example.invalid")
DIFFER = "differ on the same subject"
IMPORTED = "imported from another tool"
_SHA = "sha256:" + "a" * 64

runner = CliRunner()


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def make_capsule(store: Path, name: str = "run-1", **manifest: Any) -> Path:
    directory = store / name
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump(
            {
                "run_id": "01HZY0000000000000000000AA",
                "status": "success",
                "created_at": "2026-07-01T00:00:00Z",
                **manifest,
            }
        ),
        encoding="utf-8",
    )
    return directory


def feedback(value: Any, who: int = 0, role: str | None = None) -> Any:
    return SimpleNamespace(
        assessment_id=f"a-{who}",
        name="correct",
        source=SimpleNamespace(source_type="HUMAN", source_id=REVIEWERS[who]),
        feedback=SimpleNamespace(value=value, error=None),
        rationale=None,
        overrides=None,
        valid=True,
        create_time_ms=1_700_000_000_000 + who,
        metadata={"reviewer_role": role} if role else {},
    )


def imported(capsule: Path, *assessments: Any) -> Path:
    client = SimpleNamespace(
        get_trace=lambda trace_id: SimpleNamespace(
            info=SimpleNamespace(assessments=list(assessments))
        )
    )
    import_feedback(capsule, TRACE, client=client)
    return capsule


def native(capsule: Path, value: bool, *, subject: str = _SHA, who: str = "scorer") -> None:
    append_score(
        capsule / "scores.jsonl",
        Score(
            subject=subject,
            name="correct",
            value=value,
            value_type="boolean",
            source="code",
            evaluator_id=who,
            eval_card_digest=_SHA,
        ),
    )


def cli(*args: str) -> Any:
    result = runner.invoke(app, list(args))
    assert result.exit_code in (0, 3), result.output
    return result


def said(result: Any) -> str:
    return " ".join(result.stderr.split())


def collect(store: Path, *args: str) -> Any:
    return cli("drift", "collect", "--capsules", str(store), "--window", "..", "--json", *args)


def test_drift_collect_says_that_reviewers_differ_and_were_imported(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    for _ in range(2):  # the second read comes from the row cache
        result = collect(store)

        assert DIFFER in said(result)
        assert "2 human score(s) were imported" in said(result)
        assert all(who not in result.output for who in REVIEWERS)
        [run] = json.loads(result.stdout)["runs"]
        assert run["scores"] == {"correct": 0.5}
        assert "marks" not in run  # the single scores never reach the document


def test_agreeing_and_native_scores_get_no_note(tmp_path: Path) -> None:
    store = tmp_path / "store"
    capsule = make_capsule(store)
    native(capsule, True, who="one")
    native(capsule, True, who="two")

    result = collect(store)

    assert DIFFER not in said(result)
    assert IMPORTED not in said(result)


def test_scores_on_different_spans_are_not_a_disagreement(tmp_path: Path) -> None:
    store = tmp_path / "store"
    capsule = make_capsule(store)
    native(capsule, True)
    native(capsule, False, subject="sha256:" + "b" * 64)

    assert DIFFER not in said(collect(store))


@pytest.mark.parametrize(("dimension", "noted"), [("score:correct", True), ("model-calls", False)])
def test_detect_notes_only_the_dimension_it_reads(
    tmp_path: Path, dimension: str, noted: bool
) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    result = collect(
        store, "--emit", "detect", "--baseline", "..", "--dimension", dimension,
        "--statistic", "ks", "--threshold", "0.5",
    )  # fmt: skip

    assert (DIFFER in said(result)) is noted
    assert ("2 human score(s)" in said(result)) is noted  # a run in both windows counts once


def test_silent_failure_and_fingerprint_note_the_quality_metric(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))
    quality = ("--quality-metric", "correct", "--threshold", "0.5")

    for emit in (("silent-failure",), ("fingerprint", "--run", "01HZY0000000000000000000AA")):
        result = collect(store, "--emit", *emit, *quality)

        assert DIFFER in said(result)
        assert IMPORTED in said(result)


def test_trend_report_carries_the_caveats_as_warnings(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    result = cli(
        "trend", "--metric", "score:correct", "--capsule-dir", str(store),
        "--since", "2026-01-01T00:00:00Z",
    )  # fmt: skip

    warnings = " ".join(json.loads(result.stdout)["warnings"])
    assert DIFFER in warnings
    assert IMPORTED in warnings


def test_significance_diff_says_that_its_outcomes_were_imported(tmp_path: Path) -> None:
    baseline = imported(make_capsule(tmp_path, "base"), feedback(True, 0), feedback(False, 1))
    candidate = imported(make_capsule(tmp_path, "cand"), feedback(True, 0))

    result = cli(
        "diff", "--significance", "--baseline", str(baseline), "--candidate", str(candidate),
        "--metric", "correct", "--json",
    )  # fmt: skip

    assert DIFFER in said(result)
    assert "2 human score(s) were imported" in said(result)  # baseline
    assert "1 human score(s) were imported" in said(result)  # candidate
    assert json.loads(result.stdout)


def test_promote_significance_gate_says_the_same(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from novafabric.cli.promote import _require_score_records

    capsule = imported(make_capsule(tmp_path), feedback(True, 0), feedback(False, 1))

    _require_score_records(capsule / "scores.jsonl", "correct")

    out = " ".join(capsys.readouterr().err.split())
    assert DIFFER in out
    assert IMPORTED in out


@pytest.mark.parametrize("level", [None, "forensic"])
def test_reviewer_role_can_be_checked_without_naming_anybody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str | None
) -> None:
    if level:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    capsule = imported(make_capsule(tmp_path), feedback(True, role="clinician"))
    [score] = read_scores(capsule / "scores.jsonl")

    assert reviewer_role_matches(score, "clinician") is True
    assert reviewer_role_matches(score, "nurse") is False


def test_a_role_that_cannot_be_checked_is_unknown_not_false(tmp_path: Path) -> None:
    capsule = imported(make_capsule(tmp_path), feedback(True, role="clinician"))
    without = imported(make_capsule(tmp_path, "none"), feedback(True))
    [score] = read_scores(capsule / "scores.jsonl")

    assert reviewer_role_matches(read_scores(without / "scores.jsonl")[0], "clinician") is None
    assert reviewer_role_matches(score.model_copy(update={"external_ref": None}), "x") is None

    key = digest_key_path()
    key.write_bytes(b"k" * 32)  # another installation's key
    assert reviewer_role_matches(score, "clinician") is None
    key.unlink()
    assert reviewer_role_matches(score, "clinician") is None
    assert not key.exists()  # checking never creates a key


@pytest.mark.parametrize("consent", [None, "unreadable", [{"consent_id": "c1"}]])
def test_no_consent_record_ever_makes_content_kept(tmp_path: Path, consent: Any) -> None:
    facets = {} if consent is None else {"facets": {"conversation": {"consent": consent}}}
    capsule = make_capsule(tmp_path, **facets)

    imported(capsule, feedback("free text about a person", role="clinician"))

    written = (capsule / "scores.jsonl").read_text()
    assert REVIEWERS[0] not in written
    assert "free text about a person" not in written
    assert "clinician" not in written


def test_the_notes_of_every_name_are_those_of_each_name() -> None:
    from novafabric.drift.collect import RunRecord, every_score_note, score_notes

    runs = [
        RunRecord(
            run_id=run_id,
            created_at="2026-07-01T00:00:00Z",
            marks=(
                ("b", "trace", 0.0, False),
                ("b", "trace", 1.0, True),
                ("a", "trace", 0.0, False),
                ("a", "trace", 1.0, False),
            ),
        )
        for run_id in ("run-1", "run-2")
    ]

    assert every_score_note(runs) == score_notes(runs, "a") + score_notes(runs, "b")


MEAN = "avg(score[correct]) AS correct"


def query(store: Path, *args: str, select: str = MEAN) -> Any:
    return cli("query", "--select", select, "--capsule-dir", str(store), *args)


def test_query_says_that_reviewers_differ_and_were_imported(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    for _ in range(2):  # the second read comes from the row cache
        result = query(store, "--json")

        payload = json.loads(result.stdout)
        assert payload["rows"] == [{"correct": 0.5}]
        notes = " ".join(payload["score_caveats"])
        assert DIFFER in notes
        assert "2 human score(s) were imported" in notes
        assert all(who not in result.output for who in REVIEWERS)

    table = query(store)

    assert DIFFER in said(table)
    assert IMPORTED in said(table)
    assert DIFFER not in table.stdout  # the table itself is unchanged


@pytest.mark.parametrize(
    "args",
    [("--scope", "tree"), ("--scope", "root"), ("--group-by", "status")],
)
def test_query_notes_the_scores_a_scope_or_group_reads(
    tmp_path: Path, args: tuple[str, str]
) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    notes = " ".join(json.loads(query(store, *args, "--json").stdout)["score_caveats"])

    assert DIFFER in notes
    assert "2 human score(s)" in notes


@pytest.mark.parametrize(
    ("select", "args"),
    [
        (MEAN, ("--where", "status = error")),  # the run is filtered out
        ("avg(score[other])", ()),  # another score
        ("count()", ()),  # no score is read
    ],
)
def test_query_notes_only_the_scores_in_the_answer(
    tmp_path: Path, select: str, args: tuple[str, ...]
) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    result = query(store, *args, "--json", select=select)

    assert "score_caveats" not in json.loads(result.stdout)
    assert DIFFER not in said(query(store, *args, select=select))


def test_query_over_agreeing_native_scores_has_no_note(tmp_path: Path) -> None:
    store = tmp_path / "store"
    capsule = make_capsule(store)
    native(capsule, True, who="one")
    native(capsule, True, who="two")

    assert "score_caveats" not in json.loads(query(store, "--json").stdout)


def test_the_library_result_is_unchanged_unless_asked(tmp_path: Path) -> None:
    from novafabric.query import plan_from_query_object, run_query

    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))

    result = run_query(plan_from_query_object({}, select=MEAN), store)

    assert "score_caveats" not in result  # a caller asks for it, as the console does


@pytest.mark.parametrize("output", ["table", "csv", "json"])
def test_a_saved_view_says_the_same(tmp_path: Path, output: str) -> None:
    store = tmp_path / "store"
    views = tmp_path / "views"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))
    cli("view", "save", "mean", "--select", MEAN, "--views-dir", str(views))

    result = cli(
        "view", "run", "mean", "--format", output,
        "--views-dir", str(views), "--capsule-dir", str(store),
    )  # fmt: skip

    if output == "json":
        assert DIFFER in " ".join(json.loads(result.stdout)["score_caveats"])
    else:
        assert DIFFER in said(result)
        assert IMPORTED in said(result)
        assert DIFFER not in result.stdout


def test_the_drift_documents_carry_the_note_to_the_detectors(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))
    quality = ("--quality-metric", "correct", "--threshold", "0.5")
    documents = {
        "runs": ("--emit", "runs"),
        "detect": (
            "--emit", "detect", "--baseline", "..", "--dimension", "score:correct",
            "--statistic", "ks", "--threshold", "0.5",
        ),
        "silent-failure": ("--emit", "silent-failure", *quality),
        "fingerprint": (
            "--emit", "fingerprint", "--run", "01HZY0000000000000000000AA", *quality
        ),
    }  # fmt: skip

    for emit, args in documents.items():
        document = json.loads(collect(store, *args).stdout)

        notes = " ".join(document["score_caveats"])
        assert DIFFER in notes and IMPORTED in notes, emit
        assert all(who not in json.dumps(document) for who in REVIEWERS)
        if emit in ("detect", "silent-failure"):
            path = tmp_path / f"{emit}.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            verb = "detect" if emit == "detect" else "silent-failure"

            read = cli("drift", verb, str(path), "--json")

            assert DIFFER in said(read), emit
            assert IMPORTED in said(read), emit
            assert json.loads(read.stdout)  # the record on stdout stays one JSON document


def test_a_drift_document_without_imports_has_no_caveat_field(tmp_path: Path) -> None:
    store = tmp_path / "store"
    native(make_capsule(store), True)

    assert "score_caveats" not in json.loads(collect(store).stdout)


@pytest.mark.parametrize("given", ["a sentence", [1, {}], {"a": "b"}, None])
def test_a_detector_ignores_a_caveat_field_that_is_not_a_list_of_sentences(
    tmp_path: Path, given: Any
) -> None:
    path = tmp_path / "runs.json"
    path.write_text(
        json.dumps({"runs": [], "threshold": 0.5, "score_caveats": given}), encoding="utf-8"
    )

    result = cli("drift", "silent-failure", str(path), "--json")

    assert "Note:" not in result.stderr


def test_a_caveat_of_a_document_cannot_drive_the_terminal(tmp_path: Path) -> None:
    path = tmp_path / "runs.json"
    notes = ["\x1b]0;title\x07 [bold]x[/bold]\nsecond line", "y" * 5000]
    path.write_text(
        json.dumps({"runs": [], "threshold": 0.5, "score_caveats": notes}), encoding="utf-8"
    )

    result = cli("drift", "silent-failure", str(path), "--json")

    assert "\x1b" not in result.stderr and "\x07" not in result.stderr
    assert "[bold]x[/bold]" in result.stderr
    assert max(len(line) for line in result.stderr.splitlines()) < 600


def server(store: Path, tmp_path: Path, **options: Any) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    app = create_app(
        token="t" * 32, capsule_dir=store, db_path=tmp_path / "r.db", static_dir=None, **options
    )
    return TestClient(app)


AUTH = {"host": "127.0.0.1:4321", "Authorization": "Bearer " + "t" * 32}


def test_the_console_query_and_widget_answers_carry_the_note(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store), feedback(True, 0), feedback(False, 1))
    widget = tmp_path / "home" / "dashboards" / "mean.widget.json"
    widget.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "mean",
        "title": "Mean",
        "query": {"select": [MEAN], "since": "3650d"},
        "presentation": {"chart": "bar"},
    }
    widget.write_text(json.dumps(document), encoding="utf-8")

    with server(store, tmp_path) as client:
        query_answer = client.post(
            "/api/query", headers=AUTH, json={"q": json.dumps({"select": MEAN})}
        )
        widget_answer = client.get("/api/dashboard-widgets/mean/data", headers=AUTH)

    for answer in (query_answer, widget_answer):
        assert answer.status_code == 200, answer.text
        notes = " ".join(answer.json()["score_caveats"])
        assert DIFFER in notes and IMPORTED in notes
        assert all(who not in answer.text for who in REVIEWERS)


def test_the_console_score_list_says_which_scores_were_imported(tmp_path: Path) -> None:
    store = tmp_path / "store"
    imported(make_capsule(store, "01HZY0000000000000000000AA"), feedback(True, 0))

    with server(store, tmp_path, console_read_enabled=True) as client:
        answer = client.post(
            "/api/console/read/eval-score-list",
            headers=AUTH,
            json={"run_id": "01HZY0000000000000000000AA"},
        )

    assert answer.status_code == 200, answer.text
    assert any("1 human score(s) were imported" in w for w in answer.json()["warnings"])


def experiments(tmp_path: Path) -> tuple[Any, Any]:
    from novafabric.eval.experiment import (
        DatasetRef,
        Experiment,
        ExperimentTarget,
        ItemRun,
        TargetKind,
        finalize_experiment,
    )

    made = []
    for side, value in (("base", True), ("cand", False)):
        capsule = imported(make_capsule(tmp_path / "store", side), feedback(value, 0))
        [score] = read_scores(capsule / "scores.jsonl")
        made.append(
            finalize_experiment(
                Experiment(
                    dataset_ref=DatasetRef(
                        name="ds", version="1", dataset_hash=_SHA, split_hash=_SHA
                    ),
                    target=ExperimentTarget(kind=TargetKind.AGENT, ref="agent@1.0"),
                    runs=[
                        ItemRun(
                            item_id="1", capsule_ref=str(capsule), score_ids=[score.score_id]
                        )
                    ],
                    aggregate=[],
                    status="running",
                )
            )
        )
    return made[0], made[1]


def test_an_experiment_comparison_says_that_it_counts_imported_scores(tmp_path: Path) -> None:
    from novafabric.eval.experiment import save_experiment
    from novafabric.eval.experiment_compare import compare_experiments

    baseline, candidate = experiments(tmp_path)
    saved = tmp_path / "experiments"
    save_experiment(baseline, saved)
    save_experiment(candidate, saved)

    comparison = compare_experiments(baseline, candidate, metric="correct")
    assert comparison.score_caveats == [
        "2 human score(s) were imported from another tool; nothing shows that a person gave them"
    ]
    assert "score_caveats" not in comparison.model_dump()  # the record keeps its schema

    result = runner.invoke(
        app,
        [
            "experiment", "compare", baseline.experiment_id, candidate.experiment_id,
            "--metric", "correct", "--experiments-dir", str(saved), "--json",
        ],
    )  # fmt: skip

    assert "2 human score(s) were imported" in said(result), result.output
    assert json.loads(result.stdout)["metric"] == "correct"
