"""The console reads of the evaluation, review, experiment and job commands.

``test_console_read.py`` holds what every operation keeps to. These are the refusals and
the narrowing that are particular to these eight.
"""

# The fixtures of the registry tests are imported, and a test names them as arguments.
# ruff: noqa: F811

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.serve import console_read  # noqa: E402
from novafabric.serve.console_read import OPERATIONS  # noqa: E402
from serve.test_console_read import (  # noqa: E402, F401
    BASELINE,
    CANDIDATE,
    JOB,
    RUN,
    _client,
    _mint,
    _post,
    _run_dir,
    _score,
    _tree,
    client,
    home,
)

#: Never in a refusal: it is only in files outside the stores, or in damaged records.
SECRET = "outside-5b1e07"
#: A well-formed id that no store holds.
ABSENT = "01J000000000000000000000ZZ"


def _printed(*arguments: str, where: str, code: int = 0) -> Any:
    import importlib

    module, name = where.split(".")
    app = getattr(importlib.import_module(f"novafabric.cli.{module}"), name)
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def _result(client: TestClient, op_id: str, params: dict[str, Any]) -> Any:
    response = _post(client, op_id, params)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _assert_refused(response: Any, status: int, tmp_path: Path) -> None:
    assert response.status_code == status, response.text
    assert str(tmp_path) not in response.text
    assert SECRET not in response.text


def test_a_command_that_claims_an_item_is_not_a_read() -> None:
    assert "annotate.next" not in OPERATIONS


@pytest.mark.parametrize(
    ("op_id", "params"),
    [
        ("annotate.queue.show", {"queue_ref": "no-such-queue"}),
        ("comment.list", {"subject": "no-such-run"}),
        ("eval.score.list", {"run_id": "no-such-run"}),
        ("experiment.show", {"experiment_id": ABSENT}),
        ("experiment.compare", {"baseline": BASELINE, "candidate": ABSENT}),
        ("jobs.status", {"job_id": "no-such-job"}),
    ],
)
def test_a_missing_id_is_not_found(
    client: TestClient, tmp_path: Path, op_id: str, params: dict[str, Any]
) -> None:
    before = _tree(tmp_path)

    _assert_refused(_post(client, op_id, params), 404, tmp_path)

    assert _tree(tmp_path) == before


@pytest.mark.parametrize(
    ("op_id", "params"),
    [
        ("annotate.queue.show", {"queue_ref": "a/b"}),
        ("comment.list", {"subject": "a/b"}),
        ("comment.list", {"subject": "sha256:abc", "run_id": RUN}),
        ("comment.list", {"subject": "sha256:" + "0" * 64}),  # names no run
        ("comment.list", {"subject": "asset://prompt/triage@1", "run_id": RUN}),
        ("comment.list", {"subject": "asset://prompt/../x@1"}),
        ("comment.list", {"subject": RUN, "run_id": RUN}),
        ("eval.score.list", {"run_id": RUN, "source": "rumour"}),
        ("experiment.show", {"experiment_id": "latest"}),
        ("experiment.compare", {"baseline": BASELINE, "candidate": "x.json"}),
        ("experiment.compare", {"baseline": BASELINE, "candidate": CANDIDATE, "p1": 0.95}),
        ("experiment.compare", {"baseline": BASELINE, "candidate": CANDIDATE, "alpha": 0}),
        ("jobs.list", {"state": "lost"}),
        ("jobs.list", {"limit": 0}),
        ("jobs.list", {"limit": 1001}),
        ("jobs.status", {"job_id": "a/b"}),
    ],
)
def test_a_value_that_is_not_taken_is_refused(
    client: TestClient, op_id: str, params: dict[str, Any]
) -> None:
    response = _post(client, op_id, params)

    assert response.status_code == 422, response.text


# -- annotation queue -----------------------------------------------------------


def test_a_queue_is_found_by_its_id_as_by_its_name(client: TestClient) -> None:
    named = _result(client, "annotate.queue.show", {"queue_ref": "alpha"})

    assert _result(client, "annotate.queue.show", {"queue_ref": named["queue_id"]}) == named
    assert len(named["items"]) == 2


def test_a_reader_is_not_shown_where_a_queued_capsule_is(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    reader = _client(home, _mint("read"))

    response = _post(reader, "annotate.queue.show", {"queue_ref": "alpha"})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["items"][0]["capsule_ref"].endswith(RUN)
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("table", ["annotation_queues", "annotation_items"])
def test_a_damaged_queue_record_is_not_repeated(
    client: TestClient, home: Path, tmp_path: Path, table: str
) -> None:
    column = "queue_json" if table == "annotation_queues" else "item_json"
    with sqlite3.connect(home / "nova" / "registry.db") as conn:
        conn.execute(f"UPDATE {table} SET {column} = ?", (json.dumps({SECRET: 1}),))
    conn.close()

    _assert_refused(_post(client, "annotate.queue.show"), 422, tmp_path)


# -- comments -------------------------------------------------------------------


def test_comments_are_narrowed_as_the_command_narrows_them(client: TestClient) -> None:
    from novafabric.capsule.comments import Comment, append_comment, read_comments

    log = _run_dir() / "comments.jsonl"
    first = read_comments(log)[0]
    append_comment(
        log,
        Comment(
            subject=first.subject, subject_kind="capsule", author="alice", body="gone",
            in_reply_to=first.comment_id, tombstone=True,
        ),
    )  # fmt: skip
    append_comment(
        log, Comment(subject="sha256:" + "e" * 64, subject_kind="span", author="bob", body="span")
    )
    run = str(_run_dir())

    shown = _result(client, "comment.list", {"subject": RUN})
    everything = _result(client, "comment.list", {"subject": RUN, "all_records": True})
    span = _result(client, "comment.list", {"subject": "sha256:" + "e" * 64, "run_id": RUN})

    assert [c["body"] for c in shown] == ["second"]
    assert shown == _printed("list", "--subject", run, "--json", where="comment.app")
    assert len(everything) == 4
    assert everything == _printed(
        "list", "--subject", run, "--all", "--json", where="comment.app"
    )
    assert [c["body"] for c in span] == ["span"]
    assert span == _printed(
        "list", "--subject", "sha256:" + "e" * 64, "--capsule", run, "--json", where="comment.app"
    )


def test_the_comments_of_an_asset_are_read_from_the_registry(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    from novafabric.capsule.comments import Comment
    from novafabric.registry import asset_comments
    from novafabric.registry.store import get_connection

    subject = "asset://prompt/triage@1"
    conn = get_connection(asset_comments.default_db_path())
    asset_comments.append_comment(
        conn, Comment(subject=subject, subject_kind="asset", author="alice", body="on the asset")
    )
    conn.close()
    before = _tree(tmp_path)

    found = _result(client, "comment.list", {"subject": subject})

    assert [c["body"] for c in found] == ["on the asset"]
    assert found == _printed("list", "--subject", subject, "--json", where="comment.app")
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("name", ["comments.jsonl", "scores.jsonl"])
def test_a_linked_log_is_never_followed(
    client: TestClient, tmp_path: Path, name: str
) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text(SECRET, encoding="utf-8")
    (_run_dir() / name).unlink()
    (_run_dir() / name).symlink_to(outside)

    for op_id in ("comment.list", "eval.score.list"):
        _assert_refused(_post(client, op_id), 403, tmp_path)


def test_a_link_deeper_in_a_run_stops_its_digest(client: TestClient, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text(SECRET, encoding="utf-8")
    (_run_dir() / "outputs").mkdir(exist_ok=True)
    (_run_dir() / "outputs" / "linked").symlink_to(outside)

    _assert_refused(_post(client, "comment.list"), 422, tmp_path)


@pytest.mark.parametrize(
    ("op_id", "name"), [("comment.list", "comments.jsonl"), ("eval.score.list", "scores.jsonl")]
)
def test_a_damaged_log_is_not_repeated(
    client: TestClient, tmp_path: Path, op_id: str, name: str
) -> None:
    (_run_dir() / name).write_text(json.dumps({SECRET: 1}) + "\n", encoding="utf-8")

    _assert_refused(_post(client, op_id), 422, tmp_path)


@pytest.mark.parametrize("op_id", ["comment.list", "eval.score.list"])
def test_a_log_over_the_read_limit_is_not_read(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 10)

    _assert_refused(_post(client, op_id), 413, tmp_path)


def test_a_run_too_large_to_digest_is_not_read(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console_read, "_MAX_HASHED_BYTES", 10)

    _assert_refused(_post(client, "comment.list"), 413, tmp_path)
    # A digest the caller names needs no hashing.
    params = {"subject": "sha256:" + "0" * 64, "run_id": RUN}
    assert _result(client, "comment.list", params) == []


@pytest.mark.parametrize("op_id", ["comment.list", "eval.score.list"])
def test_a_broken_seal_is_said(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    from novafabric.eval import score_store

    monkeypatch.setattr(
        score_store, "broken_seal_message", lambda cdir: f"capsule {cdir}: {SECRET}"
    )

    response = _post(client, op_id)

    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == ["the seal of this run does not verify"]


# -- scores ---------------------------------------------------------------------


def test_scores_are_narrowed_to_a_source_as_the_command_does(client: TestClient) -> None:
    _score(_run_dir(), name="by-hand", value=False, source="human")

    found = _result(client, "eval.score.list", {"run_id": RUN, "source": "human"})

    assert [s["name"] for s in found] == ["by-hand"]
    assert found == _printed(
        "list", "--capsule", str(_run_dir()), "--source", "human", "--json",
        where="eval_card.score_app",
    )  # fmt: skip


# -- experiments ----------------------------------------------------------------


def _experiments() -> Path:
    return Path(".novafabric/experiments").resolve()


def test_a_linked_experiment_record_is_never_followed(
    client: TestClient, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(SECRET, encoding="utf-8")
    linked = "01J000000000000000000000E9"
    (_experiments() / f"{linked}.json").symlink_to(outside)

    listed = _post(client, "experiment.list")

    assert listed.status_code == 200, listed.text
    assert [e["experiment_id"] for e in listed.json()["result"]] == [BASELINE, CANDIDATE]
    assert listed.json()["warnings"] == ["1 experiment file(s) cannot be read and is not listed"]
    assert SECRET not in listed.text
    shown = _post(client, "experiment.show", {"experiment_id": linked})
    _assert_refused(shown, 404, tmp_path)
    compared = {"baseline": BASELINE, "candidate": linked}
    _assert_refused(_post(client, "experiment.compare", compared), 404, tmp_path)


@pytest.mark.parametrize("op_id", ["experiment.list", "experiment.show", "experiment.compare"])
def test_a_damaged_experiment_record_is_not_repeated(
    client: TestClient, tmp_path: Path, op_id: str
) -> None:
    (_experiments() / f"{BASELINE}.json").write_text(json.dumps({SECRET: 1}), encoding="utf-8")

    _assert_refused(_post(client, op_id), 422, tmp_path)


@pytest.mark.parametrize("op_id", ["experiment.list", "experiment.show", "experiment.compare"])
def test_an_experiment_record_over_the_read_limit_is_not_read(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op_id: str
) -> None:
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 10)

    _assert_refused(_post(client, op_id), 413, tmp_path)


def test_a_reader_is_not_shown_where_the_runs_of_an_experiment_are(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    reader = _client(home, _mint("read"))

    for op_id in ("experiment.list", "experiment.show"):
        response = _post(reader, op_id)
        assert response.status_code == 200, response.text
        assert str(tmp_path) not in response.text


def _record_elsewhere(experiment_id: str, capsule_ref: str) -> None:
    """Rewrite one stored experiment so that its first item names *capsule_ref*."""
    from novafabric.eval.experiment import (
        Experiment,
        experiment_content_hash,
    )

    path = _experiments() / f"{experiment_id}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["runs"][0]["capsule_ref"] = capsule_ref
    running = {k: v for k, v in body.items() if k not in ("content_hash", "finalized_at")}
    record = Experiment.model_validate({**running, "status": "running"})
    final = record.model_copy(
        update={"status": "finalized", "finalized_at": body["finalized_at"]}
    )
    body["content_hash"] = experiment_content_hash(final)
    path.write_text(json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize("how", ["outside", "linked", "climbing", "same-name"])
def test_a_recorded_run_outside_the_capsule_directory_is_not_read(
    client: TestClient, home: Path, tmp_path: Path, how: str
) -> None:
    """The record says where each run was; only the server's own directory is opened."""
    from novafabric.eval.experiment import load_experiment

    first = load_experiment(BASELINE).runs[0]
    name = "01J000000000000000000000C9" if how != "same-name" else Path(first.capsule_ref).name
    outside = tmp_path / "outside" / name
    outside.mkdir(parents=True)
    (outside / "capsule.yaml").write_text(json.dumps({"run_id": name}), encoding="utf-8")
    (outside / "scores.jsonl").write_text(SECRET + "\n", encoding="utf-8")
    ref = str(outside)
    if how == "linked":
        link = home / "capsules" / name
        link.symlink_to(outside, target_is_directory=True)
        ref = str(link)
    elif how == "climbing":
        ref = f"{home}/capsules/../../outside/{name}"
    _record_elsewhere(BASELINE, ref)

    response = _post(client, "experiment.compare")

    _assert_refused(response, 422, tmp_path)
    assert "capsule directory" in response.json()["detail"]


def test_two_experiments_over_different_data_are_not_compared(
    client: TestClient, tmp_path: Path
) -> None:
    from novafabric.eval.experiment import (
        DatasetRef,
        Experiment,
        ExperimentTarget,
        finalize_experiment,
        load_experiment,
        save_experiment,
    )

    base = load_experiment(BASELINE)
    other = Experiment(
        experiment_id="01J000000000000000000000E3",
        dataset_ref=DatasetRef(**{**base.dataset_ref.model_dump(), "version": "2"}),
        target=ExperimentTarget(kind="agent", ref="agent@1"),
        runs=base.runs,
        aggregate=[],
        status="running",
    )
    save_experiment(finalize_experiment(other))

    params = {"baseline": BASELINE, "candidate": other.experiment_id}
    response = _post(client, "experiment.compare", params)

    _assert_refused(response, 422, tmp_path)
    assert "dataset" in response.json()["detail"]


# -- jobs -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "arguments"),
    [
        ({"state": "queued"}, ["--state", "queued"]),
        ({"state": "failed"}, ["--state", "failed"]),
        ({"kind": "replay", "tenant": "default"}, ["--kind", "replay", "--tenant", "default"]),
        ({"kind": "other"}, ["--kind", "other"]),
        ({"limit": 1}, ["--limit", "1"]),
    ],
)
def test_jobs_are_narrowed_as_the_command_narrows_them(
    client: TestClient, params: dict[str, Any], arguments: list[str]
) -> None:
    printed = _printed("list", *arguments, "--json", where="background_jobs.app")

    assert _result(client, "jobs.list", params) == printed


def test_a_reader_is_not_shown_where_a_job_works(
    client: TestClient, home: Path, tmp_path: Path
) -> None:
    from novafabric.jobs.store import JobStore, default_jobs_db_path

    store = JobStore(default_jobs_db_path())
    claimed = store.claim_job(JOB, "worker", lease_seconds=60)
    assert claimed is not None
    store.fail(JOB, "worker", f"no file {tmp_path}/{JOB}/trace.jsonl")
    reader = _client(home, _mint("read"))

    for op_id in ("jobs.list", "jobs.status"):
        response = _post(reader, op_id)
        assert response.status_code == 200, response.text
        assert str(tmp_path) not in response.text
    assert str(tmp_path) in _post(client, "jobs.status").text  # admin reads them whole


@pytest.mark.parametrize("op_id", ["jobs.list", "jobs.status"])
def test_a_jobs_database_that_cannot_be_read_says_no_path(
    client: TestClient, home: Path, tmp_path: Path, op_id: str
) -> None:
    path = home / "nova" / "jobs.db"
    path.unlink()
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE something (x TEXT)")
    conn.close()

    _assert_refused(_post(client, op_id), 422, tmp_path)


# -- stored text, below admin ----------------------------------------------------

EMAIL = "bob@example.com"
OTHER_EMAIL = "carol@example.com"
HIDDEN = "hunter2secret"  # named as a token where it is written
KEYED = "plain-9c1f07"  # a secret only by the name of its key
PRIVATE_DIR = "/srv/team/secret-plan"
DIRTY = f"ask {EMAIL} token={HIDDEN} see {PRIVATE_DIR}/r.md"
#: Keys that name a location in a record of the server say nothing inside a map a user fills.
NESTED = {
    "api_key": KEYED,
    "path": OTHER_EMAIL,
    "capsule_ref": f"token={HIDDEN}",
    "capsule_dir": DIRTY,
    "more": [{"path": DIRTY}],
}
WITHHELD = "some text of this record is withheld or shortened for this credential"


def _registry(home: Path) -> sqlite3.Connection:
    return sqlite3.connect(home / "nova" / "registry.db")


def _change_json(
    conn: sqlite3.Connection, table: str, column: str, change: dict[str, Any]
) -> None:
    with conn:
        for rowid, text in conn.execute(f"SELECT rowid, {column} FROM {table}").fetchall():
            conn.execute(
                f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                (json.dumps({**json.loads(text), **change}), rowid),
            )
    conn.close()


def _dirty_queue(home: Path) -> None:
    _change_json(
        _registry(home),
        "annotation_queues",
        "queue_json",
        {"description": DIRTY, "extensions": NESTED},
    )
    _change_json(
        _registry(home),
        "annotation_items",
        "item_json",
        {"assignee": EMAIL, "note": DIRTY, "extensions": NESTED},
    )


def _dirty_comments(home: Path) -> None:
    from novafabric.capsule.comments import read_comments

    log = _run_dir() / "comments.jsonl"
    first = json.loads(read_comments(log)[0].model_dump_json(exclude_none=True))
    planted = {**first, "comment_id": ABSENT, "author": EMAIL, "body": DIRTY, "tags": [DIRTY]}
    with log.open("a", encoding="utf-8") as lines:
        lines.write(json.dumps(planted) + "\n")


def _dirty_scores(home: Path) -> None:
    log = _run_dir() / "scores.jsonl"
    first = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    planted = {
        **first,
        "score_id": ABSENT,
        "name": DIRTY,
        "evaluator_id": EMAIL,
        "reviewer_role": DIRTY,
        "external_ref": DIRTY,
    }
    with log.open("a", encoding="utf-8") as lines:
        lines.write(json.dumps(planted) + "\n")


def _dirty_configs(home: Path) -> None:
    from novafabric.eval.score_config import ScoreConfig
    from novafabric.eval.score_config_catalog import register_config_record

    register_config_record(
        ScoreConfig(name="planted", value_type="boolean", description=DIRTY, extensions=NESTED)
    )


def _dirty_experiments(home: Path) -> None:
    from novafabric.eval.experiment import Experiment, experiment_content_hash

    for experiment_id in (BASELINE, CANDIDATE):
        path = _experiments() / f"{experiment_id}.json"
        body = json.loads(path.read_text(encoding="utf-8"))
        body["dataset_ref"]["name"] = DIRTY
        body["target"]["label"] = DIRTY
        body["runs"][0]["item_id"] = DIRTY
        running = {k: v for k, v in body.items() if k not in ("content_hash", "finalized_at")}
        record = Experiment.model_validate({**running, "status": "running"})
        final = record.model_copy(
            update={"status": "finalized", "finalized_at": body["finalized_at"]}
        )
        body["content_hash"] = experiment_content_hash(final)
        path.write_text(json.dumps(body), encoding="utf-8")


def _dirty_jobs(home: Path) -> None:
    from novafabric.jobs.store import JobStore, default_jobs_db_path

    store = JobStore(default_jobs_db_path())
    store.enqueue("replay", {**NESTED, "note": DIRTY}, job_id="job-planted")
    assert store.claim_job("job-planted", EMAIL, lease_seconds=60) is not None
    store.fail("job-planted", EMAIL, DIRTY)


def _dirty_contexts(home: Path) -> None:
    """A turn id may hold anything but a space; it is the text this record repeats."""
    path = _run_dir() / "capsule.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    turn = f"{EMAIL}:{PRIVATE_DIR}:token={HIDDEN}"

    def plant(value: Any) -> None:
        if isinstance(value, dict):
            if "context_root" in value:
                value["turn_ref"] = turn
            for item in value.values():
                plant(item)
        elif isinstance(value, list):
            for item in value:
                plant(item)

    plant(data)
    path.write_text(json.dumps(data), encoding="utf-8")


#: Every evaluation, review and job read that returns text somebody wrote.
_PLANTS: dict[str, tuple[Callable[[Path], None], dict[str, Any]]] = {
    "annotate.queue.list": (_dirty_queue, {}),
    "annotate.queue.show": (_dirty_queue, {"queue_ref": "alpha"}),
    "comment.list": (_dirty_comments, {"subject": RUN}),
    "eval.score.list": (_dirty_scores, {"run_id": RUN}),
    "eval.score.config.list": (_dirty_configs, {"all_versions": True}),
    "experiment.list": (_dirty_experiments, {}),
    "experiment.show": (_dirty_experiments, {"experiment_id": BASELINE}),
    "experiment.compare": (_dirty_experiments, {"baseline": BASELINE, "candidate": CANDIDATE}),
    "hitl.context.verify": (_dirty_contexts, {"run_id": RUN}),
    "jobs.list": (_dirty_jobs, {}),
    "jobs.status": (_dirty_jobs, {"job_id": "job-planted"}),
}


@pytest.mark.parametrize("op_id", sorted(_PLANTS))
def test_below_admin_stored_text_is_cleaned(
    client: TestClient, home: Path, tmp_path: Path, op_id: str
) -> None:
    plant, params = _PLANTS[op_id]
    plant(home)
    reader = _client(home, _mint("read"))

    response = _post(reader, op_id, params)

    assert response.status_code == 200, response.text
    for private in (EMAIL, OTHER_EMAIL, HIDDEN, KEYED, PRIVATE_DIR, str(tmp_path)):
        assert private not in response.text, private
    assert "[MASKED:email]" in response.text
    assert WITHHELD in response.json()["warnings"]


@pytest.mark.parametrize("op_id", sorted(_PLANTS))
def test_admin_reads_stored_text_as_it_is(client: TestClient, home: Path, op_id: str) -> None:
    plant, params = _PLANTS[op_id]
    plant(home)

    response = _post(client, op_id, params)

    assert response.status_code == 200, response.text
    for stored in (EMAIL, PRIVATE_DIR):
        assert stored in response.text, stored
    assert WITHHELD not in response.json()["warnings"]


@pytest.mark.parametrize(
    ("op_id", "key"),
    [
        ("experiment.list", "content_hash"),
        ("experiment.show", "content_hash"),
        ("eval.score.config.list", "content_digest"),
    ],
)
def test_below_admin_no_hash_of_a_withheld_text_is_shown(
    client: TestClient, home: Path, op_id: str, key: str
) -> None:
    """A hash over the record would confirm a guess of what is withheld from it."""
    plant, params = _PLANTS[op_id]
    plant(home)
    reader = _client(home, _mint("read"))

    whole = _records(_result(client, op_id, params))
    shown = _records(_result(reader, op_id, params))

    assert len(shown) == len(whole)
    changed = [theirs for theirs, mine in zip(shown, whole) if theirs != mine]
    assert changed
    for record in changed:
        assert record[key] == "[REDACTED]", record
    for theirs, mine in zip(shown, whole):
        if theirs == mine:
            assert theirs[key].startswith("sha256:")


def _records(result: Any) -> list[dict[str, Any]]:
    return result if isinstance(result, list) else [result]
