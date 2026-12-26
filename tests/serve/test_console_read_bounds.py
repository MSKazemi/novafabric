"""What bounds the console reads that read many files, and what they keep to themselves.

The deadline is set to one that has passed, so no test waits for time.
"""

# The fixtures of the registry tests are imported, and a test names them as arguments.
# ruff: noqa: F811

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import console_read  # noqa: E402
from novafabric.serve.console_read import OPERATIONS, ReadStores  # noqa: E402
from serve.test_console_read import (  # noqa: E402, F401
    BASELINE,
    CANDIDATE,
    JOB,
    PARAMS,
    PRESERVATION,
    RUN,
    _client,
    _mint,
    _post,
    _run_dir,
    _score,
    client,
    home,
)


def _expired() -> ReadStores:
    """The stores of the test server, for a request whose time is over."""
    stores = ReadStores.of_this_server(capsules=Path(_run_dir()).parent)
    return replace(stores, deadline=time.monotonic() - 1)


def _run_expired(op_id: str, params: dict[str, Any] | None = None) -> None:
    op = OPERATIONS[op_id]
    given = op.params.model_validate(PARAMS[op_id] if params is None else params)
    op.run(_expired(), given, op.max_rows)


def _experiments() -> Path:
    return Path(".novafabric/experiments").resolve()


def _record(experiment_id: str, runs: list[dict[str, Any]]) -> None:
    """Store experiment *experiment_id* again with *runs* as its items."""
    from novafabric.eval.experiment import Experiment, experiment_content_hash

    path = _experiments() / f"{experiment_id}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["runs"] = runs
    running = {k: v for k, v in body.items() if k not in ("content_hash", "finalized_at")}
    record = Experiment.model_validate({**running, "status": "running"})
    final = record.model_copy(update={"status": "finalized", "finalized_at": body["finalized_at"]})
    body["content_hash"] = experiment_content_hash(final)
    path.write_text(json.dumps(body), encoding="utf-8")


def _items_of_one_run(experiment_id: str, count: int) -> None:
    """*count* items that all name the run of the first one."""
    path = _experiments() / f"{experiment_id}.json"
    first = json.loads(path.read_text(encoding="utf-8"))["runs"][0]
    _record(experiment_id, [{**first, "item_id": f"item-{n}"} for n in range(count)])


def _counted_score_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    from novafabric.eval import score_store

    reads: list[Path] = []
    real = score_store.capsule_scores

    def counted(directory: Any, data_dir: Any = None) -> Any:
        reads.append(Path(directory))
        return real(directory, data_dir)

    monkeypatch.setattr(score_store, "capsule_scores", counted)
    return reads


# -- experiment compare ----------------------------------------------------------


def test_a_comparison_reads_the_scores_of_each_run_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for experiment_id in (BASELINE, CANDIDATE):
        _items_of_one_run(experiment_id, 20)
    reads = _counted_score_reads(monkeypatch)

    response = _post(client, "experiment.compare")

    assert response.status_code == 200, response.text
    assert len(response.json()["result"]["per_item"]) == 20
    assert len(reads) == len(set(reads)) == 2


def test_a_comparison_past_its_time_reads_no_scores(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted_score_reads(monkeypatch)

    with pytest.raises(TimeoutError):
        _run_expired("experiment.compare")

    assert reads == []


def test_a_comparison_stops_between_items_when_its_time_is_over(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every item names one run, so only the check per item can stop it."""
    from novafabric.eval import experiment_compare

    for experiment_id in (BASELINE, CANDIDATE):
        _items_of_one_run(experiment_id, 20)
    stores = replace(_expired(), deadline=time.monotonic() + 3600)
    judged: list[str] = []
    real = experiment_compare._ScoreLog.judged

    def late(*arguments: Any) -> Any:
        judged.append("item")
        monkeypatch.setattr(console_read.time, "monotonic", lambda: float("inf"))
        return real(*arguments)

    monkeypatch.setattr(experiment_compare._ScoreLog, "judged", late)
    op = OPERATIONS["experiment.compare"]

    with pytest.raises(TimeoutError):
        op.run(stores, op.params.model_validate(PARAMS["experiment.compare"]), op.max_rows)

    assert judged == ["item"]


def test_the_score_logs_of_a_comparison_are_held_to_one_total(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted_score_reads(monkeypatch)
    path = _experiments() / f"{BASELINE}.json"
    first = json.loads(path.read_text(encoding="utf-8"))["runs"][0]
    log = Path(first["capsule_ref"]) / "scores.jsonl"
    # Room for the first log, not for the four of the two experiments.
    monkeypatch.setattr(console_read, "_MAX_COMPARED_BYTES", log.stat().st_size + 1)

    response = _post(client, "experiment.compare")

    assert response.status_code == 413, response.text
    assert "score logs" in response.json()["detail"]
    assert "nova experiment compare" in response.json()["detail"]
    assert len(reads) == 1


# -- experiment list and hashing -------------------------------------------------


def test_a_list_of_experiments_stops_when_its_time_is_over(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.eval import experiment

    read: list[Path] = []
    real = experiment._read_record_bytes

    def counted(path: Path, **options: Any) -> bytes:
        read.append(path)
        return real(path, **options)

    monkeypatch.setattr(experiment, "_read_record_bytes", counted)

    with pytest.raises(TimeoutError):
        _run_expired("experiment.list")

    assert read == []


def test_a_run_is_not_measured_past_the_time_of_the_request(client: TestClient) -> None:
    with pytest.raises(TimeoutError):
        console_read._hold_run_size(_expired(), _run_dir())


def test_a_run_is_not_hashed_past_the_time_of_the_request(client: TestClient) -> None:
    from novafabric.capsule.comments import capsule_subject_digest

    (_run_dir() / "outputs.bin").write_bytes(b"x" * (3 << 20))
    asked: list[None] = []

    def check() -> None:
        asked.append(None)
        if len(asked) > 2:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        capsule_subject_digest(_run_dir(), check=check)

    assert len(asked) == 3
    assert capsule_subject_digest(_run_dir(), check=lambda: None) == capsule_subject_digest(
        _run_dir()
    )


def test_a_comment_list_past_its_time_hashes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.evidence import merkle

    hashed: list[str] = []
    real = merkle._file_leaf

    def counted(directory: Path, rel: str, *rest: Any) -> bytes:
        hashed.append(rel)
        return real(directory, rel, *rest)

    monkeypatch.setattr(merkle, "_file_leaf", counted)

    with pytest.raises(TimeoutError):
        _run_expired("comment.list")

    assert hashed == []


# -- what a reader below admin gets ----------------------------------------------

#: A traceback as a job may store it. The space in the path keeps its tail from the
#: path rules, and no rule knows prose.
TRACEBACK = (
    'Traceback (most recent call last):\n  File "/opt/my data/tenantA/caps.yaml", line 1\n'
    "ValueError: the quarterly numbers of tenant A do not add up"
)
WITHHELD = "some text of this record is withheld or shortened for this credential"


def _failed_job() -> None:
    from novafabric.jobs.store import JobStore, default_jobs_db_path

    store = JobStore(default_jobs_db_path())
    assert store.claim_job(JOB, "worker", lease_seconds=60) is not None
    store.fail(JOB, "worker", TRACEBACK)


@pytest.mark.parametrize("op_id", ["jobs.list", "jobs.status"])
def test_below_admin_the_error_text_of_a_job_is_withheld(
    client: TestClient, home: Path, op_id: str
) -> None:
    _failed_job()
    reader = _client(home, _mint("read"))

    response = _post(reader, op_id)

    assert response.status_code == 200, response.text
    for private in ("tenantA", "caps.yaml", "quarterly", "Traceback"):
        assert private not in response.text, private
    assert WITHHELD in response.json()["warnings"]
    result = response.json()["result"]
    jobs = result["jobs"] if op_id == "jobs.list" else [result]
    errors = {job["job_id"]: job["error"] for job in jobs}
    assert errors[JOB] == "[REDACTED]"
    assert all(error is None for job_id, error in errors.items() if job_id != JOB)
    assert "quarterly" in _post(client, op_id).text  # admin reads it whole


@pytest.mark.parametrize(
    "block",
    ["reseal", "ltv"],
)
def test_below_admin_preservation_findings_are_cleaned(
    client: TestClient, home: Path, block: str
) -> None:
    # An algorithm identifier may have the shape of a key, and a finding repeats it.
    key = "sk-ant-" + "a1b2c3d4" * 4
    facet = json.loads(
        (PRESERVATION / "valid-reseal-ltv-chain.json").read_text(encoding="utf-8")
    )
    facet["crypto_migration"][0]["to_alg"] = key
    facet["ltv_renewal_chain"][0]["new_hash_alg"] = key
    directory = _run_dir().with_name("01J000000000000000000000F1")
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": directory.name, "facets": {"preservation": facet}}),
        encoding="utf-8",
    )
    op_id = f"preservation.{block}.verify"
    params = {"run_id": directory.name}

    response = _post(_client(home, _mint("read")), op_id, params)

    assert response.status_code == 200, response.text
    assert key not in response.text
    assert WITHHELD in response.json()["warnings"]
    assert key in _post(client, op_id, params).text


# -- the server log --------------------------------------------------------------

#: Only in a damaged record.
PRIVATE = "outside-77c0d2"


@pytest.mark.parametrize("op_id", ["experiment.list", "experiment.show", "experiment.compare"])
@pytest.mark.parametrize("damage", ["unknown-field", "wrong-value"])
def test_the_text_of_a_damaged_experiment_record_is_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture, op_id: str, damage: str
) -> None:
    path = _experiments() / f"{BASELINE}.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    if damage == "unknown-field":
        body[PRIVATE] = PRIVATE
    else:
        body["experiment_id"] = PRIVATE  # the validator of the record quotes it
    path.write_text(json.dumps(body), encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        response = _post(client, op_id)

    assert response.status_code == 422, response.text
    assert "refused" in caplog.text
    assert PRIVATE not in caplog.text
    assert BASELINE in caplog.text  # which record it is stays in the log


def test_a_run_name_from_a_record_is_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    path = _experiments() / f"{BASELINE}.json"
    first = json.loads(path.read_text(encoding="utf-8"))["runs"][0]
    _record(BASELINE, [{**first, "capsule_ref": f"/elsewhere/{PRIVATE}"}])

    with caplog.at_level(logging.WARNING):
        response = _post(client, "experiment.compare")

    assert response.status_code == 422, response.text
    assert "capsule directory" in response.json()["detail"]
    assert "refused" in caplog.text
    assert PRIVATE not in caplog.text


# -- corrections ------------------------------------------------------------------


def _reversed_chain(count: int) -> tuple[list[Any], str, str]:
    """A score corrected *count* times, the latest record first; the ids of both ends."""
    from novafabric.eval.scores import Score

    fields: dict[str, Any] = {
        "subject": "sha256:" + "a" * 64, "name": "m", "value": True, "value_type": "boolean",
        "source": "code", "evaluator_id": "t", "eval_card_digest": "sha256:" + "b" * 64,
    }  # fmt: skip
    ids = [f"01J{n:023d}" for n in range(count)]
    records = [Score(score_id=ids[0], **fields)]
    records += [
        Score(score_id=ids[n], supersedes=ids[n - 1], **fields) for n in range(1, count)
    ]
    return records[::-1], ids[0], ids[-1]


def test_a_chain_of_corrections_is_followed_once_whatever_the_order() -> None:
    from novafabric.eval.experiment_compare import _ScoreLog, judged_scores

    records, first, last = _reversed_chain(2000)
    steps: list[None] = []

    wanted = _ScoreLog(records).with_corrections({first}, lambda: steps.append(None))

    assert len(steps) == len(wanted) == 2000  # one step for each id, none repeated
    assert [s.score_id for s in judged_scores({first}, records, "m")] == [last]


def test_the_walk_of_one_chain_stops_when_its_time_is_over() -> None:
    from novafabric.eval.experiment_compare import _ScoreLog

    records, first, _last = _reversed_chain(100)
    steps: list[None] = []

    def check() -> None:
        steps.append(None)
        if len(steps) > 2:
            raise TimeoutError

    with pytest.raises(TimeoutError):
        _ScoreLog(records).with_corrections({first}, check)

    assert len(steps) == 3


# -- the report of an aborted replay ---------------------------------------------

#: What was raised, as a replay report says it in more than one place.
RAISED = "cannot open /opt/my data/tenantA/caps.yaml of the quarterly numbers"


@pytest.mark.parametrize("state", ["failed", "succeeded"])
@pytest.mark.parametrize("op_id", ["jobs.list", "jobs.status"])
def test_below_admin_the_report_of_a_replay_repeats_no_error(
    client: TestClient, home: Path, op_id: str, state: str
) -> None:
    from novafabric.jobs.store import JobStore, default_jobs_db_path

    report = {
        "status": "aborted",
        "mode": "mocked",
        "error": {"type": "FatalCheckFailed", "message": RAISED, "guard": RAISED},
        "divergence_reason": RAISED,
        "exact_reasons": [RAISED],
        "fidelity": {
            "verdict": "failed",
            "reason": RAISED,
            "checks": [{"name": "exit", "equal": False, "detail": RAISED}],
        },
        "replay_contract": {"violations": [{"kind": "divergence", "message": RAISED}]},
    }
    store = JobStore(default_jobs_db_path())
    assert store.claim_job(JOB, "worker", lease_seconds=60) is not None
    if state == "failed":
        store.fail(JOB, "worker", f"replay aborted: {RAISED}", {"report": report})
    else:
        store.finish(JOB, "worker", {"report": report})
    reader = _client(home, _mint("read"))

    response = _post(reader, op_id)

    assert response.status_code == 200, response.text
    for private in ("tenantA", "caps.yaml", "quarterly"):
        assert private not in response.text, private
    assert WITHHELD in response.json()["warnings"]
    result = response.json()["result"]
    jobs = result["jobs"] if op_id == "jobs.list" else [result]
    shown = next(job for job in jobs if job["job_id"] == JOB)["result"]["report"]
    # What NovaFabric itself says about the replay stays.
    assert shown["status"] == "aborted"
    assert shown["error"]["type"] == "FatalCheckFailed"
    assert shown["fidelity"]["verdict"] == "failed"
    assert shown["fidelity"]["checks"][0] == {
        "name": "exit", "equal": False, "detail": "[REDACTED]",
    }  # fmt: skip
    assert shown["replay_contract"]["violations"][0]["kind"] == "divergence"
    assert RAISED in _post(client, op_id).json().__str__()  # admin reads it whole


# -- AI-BOM validation -----------------------------------------------------------


def test_validation_of_a_bom_can_be_stopped_between_items() -> None:
    from novafabric.compliance.export.aibom import AIBOMExporter

    steps: list[None] = []

    def check() -> None:
        steps.append(None)
        if len(steps) > 2:
            raise TimeoutError

    for payload in (
        {"components": [1] * 50},
        {"components": [{"externalReferences": [1] * 50}]},
        {"components": [{"type": "machine-learning-model", "hashes": [{}] * 50}]},
        {"metadata": {"properties": [1] * 50}},
    ):
        steps.clear()
        with pytest.raises(TimeoutError):
            AIBOMExporter.validate(payload, check=check)
        assert len(steps) == 3, payload


def _bom(components: list[Any]) -> None:
    (_run_dir() / "aibom.json").write_text(
        json.dumps({"components": components}), encoding="utf-8"
    )


def test_an_aibom_is_not_validated_past_the_time_of_the_request(client: TestClient) -> None:
    _bom([1] * 50)

    with pytest.raises(TimeoutError):
        _run_expired("aibom.validate", {"run_id": RUN})


def test_one_aibom_is_validated_at_a_time_and_other_reads_go_on(
    home: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli import aibom

    _bom([])
    real, started, go_on = aibom.aibom_validate_record, threading.Event(), threading.Event()

    def held(payload: dict[str, Any], **options: Any) -> Any:
        started.set()
        assert go_on.wait(10)
        return real(payload, **options)

    monkeypatch.setattr(aibom, "aibom_validate_record", held)
    params = {"run_id": RUN}

    with _client(home) as running, ThreadPoolExecutor(1) as pool:
        first = pool.submit(_post, running, "aibom.validate", params)
        try:
            assert started.wait(10)
            second = _post(running, "aibom.validate", params)
            other = _post(running, "jobs.list")
        finally:
            go_on.set()
        assert first.result().status_code == 200, first.result().text

    assert second.status_code == 429, second.text
    assert second.headers["Retry-After"]
    assert other.status_code == 200, other.text


# -- a facets that is no mapping, and a damaged score log -------------------------


@pytest.mark.parametrize("op_id", ["provenance.show", "provenance.watermark.show"])
def test_a_facets_that_is_no_mapping_is_refused(client: TestClient, op_id: str) -> None:
    directory = _run_dir().with_name("01J000000000000000000000F2")
    directory.mkdir()

    def answered(facets: Any) -> Any:
        (directory / "capsule.yaml").write_text(
            json.dumps({"run_id": directory.name, "facets": facets}), encoding="utf-8"
        )
        return _post(client, op_id, {"run_id": directory.name})

    empty = answered({})  # the control: this capsule is otherwise read
    assert empty.status_code == 200, empty.text
    assert answered([]).status_code == 422


def test_the_text_of_a_damaged_score_line_is_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    (_run_dir() / "scores.jsonl").write_text(
        json.dumps({"name": PRIVATE}) + "\n", encoding="utf-8"
    )

    with caplog.at_level(logging.WARNING):
        response = _post(client, "eval.score.list")

    assert response.status_code == 422, response.text
    assert PRIVATE not in caplog.text
    assert "ScoreRecordError: scores.jsonl" in caplog.text
