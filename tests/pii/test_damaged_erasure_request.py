"""A row of the erasure queue that cannot be read is in an unknown state, for every reader."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import traceback
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric._stored_record import StoredRecordError
from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq
from novafabric.pii.dek import DEKStore

BAD, GOOD, NEW = "subj-bad", "subj-good", "subj-new"
TOKEN = "t" + "est-token"

#: A byte that is not UTF-8 after the text, as a partial write or a bad disk leaves it.
_BYTE = "{0} = CAST(CAST({0} AS BLOB) || x'ff' AS TEXT)"

#: Damage after which nothing shows whose row it is.
NAMELESS = {
    "subject": _BYTE.format("subject_id"),
    "subject-type": "subject_id = CAST(subject_id AS BLOB)",
    "subject-other": "subject_id = 'subj-bad-2'",
    "hash": _BYTE.format("subject_sha256"),
}
#: Damage of any other column that every row has.
NAMED = {
    "state": _BYTE.format("state"),
    "state-word": "state = 'DONE'",
    "requested": _BYTE.format("requested_at"),
    "requested-word": "requested_at = 'yesterday'",
    "capsules": "capsule_ids = '{\"subj-bad\": 1}'",
    "reason": _BYTE.format("reason"),
    "requested-by-type": "requested_by = CAST('subj-bad' AS BLOB)",
    "error": "error_detail = x'ff'",
    "id": _BYTE.format("request_id"),
}
#: Damage of what a COMPLETED row has besides.
PROOF = {
    "executed": "executed_at = NULL",
    "executed-word": "executed_at = 'subj-bad'",
    "receipt": _BYTE.format("receipt_json"),
    "receipt-type": "receipt_json = '[\"subj-bad\"]'",
    "receipt-edited": "receipt_json = replace(receipt_json, 'subj-bad', 'subj-new')",
    "receipt-none": "receipt_json = NULL, receipt_sha256 = NULL",
    # The receipt still says that the key was destroyed.
    "state-failed": "state = 'FAILED'",
    "state-held": "state = 'HELD'",
    "state-deferred": "state = 'DEFERRED'",
    "state-pending": "state = 'PENDING', executed_at = NULL",
}
ANY = {**NAMELESS, **NAMED, **PROOF}


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    store = DEKStore(home / "dek.db")
    for subject in (BAD, GOOD):
        store.get_or_create_dek(subject)
    store.close()
    return home


def _request(home: Path, subject: str) -> eq.ErasureRequestRecord:
    queue = eq.open_erasure_queue(home)
    try:
        request = queue.find_pending(subject) or queue.create_request(subject_id=subject)
        return eq.execute_request(queue, request, home=home)
    finally:
        queue.close()


def _damage(home: Path, change: str) -> None:
    conn = sqlite3.connect(home / "erasure.db")
    with conn:
        done = conn.execute(f"UPDATE erasure_requests SET {change} WHERE subject_id = '{BAD}'")
        assert done.rowcount == 1
    conn.close()


def _subjects(home: Path) -> set[str]:
    store = DEKStore(home / "dek.db")
    try:
        return {r.subject_id for r in store.list_subjects()}
    finally:
        store.close()


def _list(*args: str) -> Any:
    return CliRunner().invoke(app, ["pii", "erasure-queue", "list", *args])


def _client(home: Path) -> TestClient:
    from novafabric.serve.app import create_app

    (home / "capsules").mkdir(exist_ok=True)
    served = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    return TestClient(served, base_url="http://localhost", raise_server_exceptions=False)


HEADERS = {"Authorization": f"Bearer {TOKEN}"}


# ------------------------------------------------------------------ a new request


@pytest.mark.parametrize("damage", ANY)
def test_a_repeat_is_not_completed_on_a_proof_that_cannot_be_read(
    home: Path, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    assert _request(home, BAD).state == eq.STATE_COMPLETED
    _damage(home, ANY[damage])

    with caplog.at_level(logging.DEBUG):
        again = _request(home, BAD)

    # Not erased "again", and not a subject that was never here either.
    assert (again.state, again.error_class) == (eq.STATE_FAILED, "StoredRecordError")
    assert "cannot be read" in (again.error_detail or "")
    assert BAD not in str(again.receipt)
    assert not any(BAD in str(vars(r)) for r in caplog.records)


@pytest.mark.parametrize("damage", ANY)
def test_the_erasures_of_other_subjects_go_on(home: Path, damage: str) -> None:
    _request(home, BAD)
    _damage(home, ANY[damage])

    first, again = _request(home, GOOD), _request(home, GOOD)

    assert first.state == again.state == eq.STATE_COMPLETED
    assert (again.receipt or {})["prior_receipt_sha256"] == first.receipt_sha256
    assert _subjects(home) == set()
    # A subject that has no key and no request: absent only if no row may be its.
    unknown = _request(home, NEW)
    assert unknown.state == eq.STATE_FAILED
    expected = "StoredRecordError" if damage in NAMELESS else "subject_not_found"
    assert unknown.error_class == expected


@pytest.mark.parametrize("damage", {**NAMELESS, **NAMED})
def test_a_damaged_open_request_does_not_stop_a_new_one(home: Path, damage: str) -> None:
    queue = eq.open_erasure_queue(home)
    queue.create_request(subject_id=BAD)
    queue.close()
    _damage(home, {**NAMELESS, **NAMED}[damage])

    assert _request(home, BAD).state == eq.STATE_COMPLETED
    assert _subjects(home) == {GOOD}


# ------------------------------------------------------------------ reading


@pytest.mark.parametrize("damage", ANY)
def test_a_request_is_not_read_by_its_id_nor_called_absent(home: Path, damage: str) -> None:
    whole = _request(home, GOOD).request_id
    damaged = _request(home, BAD).request_id
    _damage(home, ANY[damage])

    queue = eq.open_erasure_queue(home)
    with pytest.raises(StoredRecordError) as refused:
        queue.get(damaged)
    assert queue.get(whole) is not None
    if damage != "id":
        assert queue.get("01NOPE") is None
    queue.close()
    # A server logs the whole chain of the error.
    assert BAD not in "".join(traceback.format_exception(refused.value))


@pytest.mark.parametrize("damage", ANY)
def test_the_list_shows_the_others_and_the_damaged_row_as_unknown(
    home: Path, damage: str
) -> None:
    whole = _request(home, GOOD)
    damaged = _request(home, BAD)
    _damage(home, ANY[damage])

    result = _list("--json")

    assert result.exit_code == 1  # the list is not all there is to know
    assert BAD not in result.output
    assert "1 erasure request(s)" in result.stderr and "cannot be read" in result.stderr
    doc = json.loads(result.stdout)
    assert (doc["count"], doc["unreadable"]) == (2, 1)
    states = {row["request_id"]: row["state"] for row in doc["requests"]}
    assert states == {
        whole.request_id: "COMPLETED",
        None if damage == "id" else damaged.request_id: "UNKNOWN",
    }


@pytest.mark.parametrize("damage", ["subject", "id"])
def test_the_table_shows_it_as_unknown_too(home: Path, damage: str) -> None:
    _request(home, BAD)
    _damage(home, ANY[damage])
    table = _list()
    assert table.exit_code == 1
    assert "UNKNOWN" in table.stdout and BAD not in table.output


@pytest.mark.parametrize("damage", ["subject", "hash", "state", "id", "receipt"])
def test_a_filter_never_hides_a_row_that_may_match(home: Path, damage: str) -> None:
    _request(home, BAD)
    _damage(home, ANY[damage])

    for args in (["--subject", BAD], ["--state", "COMPLETED"], ["--state", "HELD"]):
        result = _list("--json", *args)
        doc = json.loads(result.stdout)
        assert (result.exit_code, doc["unreadable"]) == (1, 1), args
        assert [row["state"] for row in doc["requests"]] == ["UNKNOWN"]
    # The list of another subject is whole when the row shows that it is not theirs.
    other = _list("--json", "--subject", GOOD)
    unreadable = int(damage in NAMELESS)
    assert json.loads(other.stdout)["unreadable"] == unreadable
    assert other.exit_code == unreadable


def test_a_damaged_row_beyond_the_limit_is_still_counted(home: Path) -> None:
    _request(home, BAD)
    _request(home, GOOD)
    _damage(home, ANY["state"])

    result = _list("--json", "--limit", "1")

    doc = json.loads(result.stdout)
    assert result.exit_code == 1
    assert (doc["count"], doc["truncated"], doc["unreadable"]) == (1, True, 1)
    assert doc["requests"][0]["state"] == "COMPLETED"


@pytest.mark.parametrize("state", ["FAILED", "HELD", "DEFERRED"])
def test_the_receipt_of_a_repeated_erasure_is_a_completed_one_too(home: Path, state: str) -> None:
    _request(home, BAD)
    repeat = _request(home, BAD)
    assert (repeat.receipt or {})["kind"] == "already_erased"
    conn = sqlite3.connect(home / "erasure.db")
    with conn:
        conn.execute(
            "UPDATE erasure_requests SET state = ? WHERE request_id = ?",
            (state, repeat.request_id),
        )
    conn.close()

    doc = json.loads(_list("--json").stdout)

    assert [row["state"] for row in doc["requests"]] == ["UNKNOWN", "COMPLETED"]


def test_the_status_route_reads_the_queue_off_the_event_loop(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention import derived

    _request(home, GOOD)
    on_the_loop: dict[str, bool] = {}

    def watched(name: str, original: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
                on_the_loop[name] = True
            except RuntimeError:
                on_the_loop[name] = False
            return original(*args, **kwargs)

        return call

    monkeypatch.setattr(eq, "ErasureQueue", watched("open", eq.ErasureQueue))
    monkeypatch.setattr(eq, "all_rows", watched("rows", eq.all_rows))
    monkeypatch.setattr(derived, "not_erased", watched("stores", derived.not_erased))

    answer = _client(home).get("/api/compliance/erasure/status", headers=HEADERS)

    assert [r["state"] for r in answer.json()["requests"]] == ["COMPLETED"]
    assert on_the_loop == {"open": False, "rows": False, "stores": False}


@pytest.mark.parametrize("damage", ["subject", "state", "id", "error", "receipt", "state-failed"])
def test_the_status_route_names_the_state_as_unknown(home: Path, damage: str) -> None:
    whole = _request(home, GOOD).request_id
    _request(home, BAD)
    _damage(home, ANY[damage])
    client = _client(home)

    url = "/api/compliance/erasure/status"
    answer = client.get(url, headers=HEADERS)
    one = client.get(url, headers=HEADERS, params={"subject_id": BAD})
    other = client.get(url, headers=HEADERS, params={"subject_id": GOOD})

    assert answer.status_code == 200, answer.text
    assert BAD not in answer.text + one.text + other.text
    assert [r["state"] for r in answer.json()["requests"]] == ["UNKNOWN", "COMPLETED"]
    assert answer.json()["unreadable"] == 1
    assert [r["state"] for r in one.json()["requests"]] == ["UNKNOWN"]
    assert [r["request_id"] for r in other.json()["requests"]][-1] == whole
    assert other.json()["unreadable"] == int(damage in NAMELESS)
    # An unknown row has the keys of any other.
    [unknown, known] = answer.json()["requests"]
    assert unknown.keys() == known.keys()


@pytest.mark.parametrize("damage", ["subject", "state", "receipt", "state-failed"])
def test_the_request_route_calls_nothing_erased_or_absent(home: Path, damage: str) -> None:
    _request(home, BAD)
    _damage(home, ANY[damage])
    client = _client(home)

    def post(subject: str) -> Any:
        body = {"subject_id": subject, "capsule_ids": [], "confirmed": True}
        return client.post("/api/compliance/erasure/request", headers=HEADERS, json=body)

    again, other = post(BAD), post(GOOD)

    assert again.status_code == 422  # not the 404 of a subject that has nothing to erase
    assert again.json()["erased"] is False
    assert "cannot be read" in again.json()["detail"] and BAD not in again.text
    assert other.status_code == 200 and other.json()["erased"] is True


def test_a_queue_without_damage_says_so(home: Path) -> None:
    _request(home, GOOD)
    _request(home, NEW)  # FAILED: no key
    result = _list("--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["unreadable"] == 0
    answer = _client(home).get("/api/compliance/erasure/status", headers=HEADERS)
    assert answer.json()["unreadable"] == 0
    assert [r["state"] for r in answer.json()["requests"]] == ["FAILED", "COMPLETED"]


def test_a_completed_request_is_never_written_without_its_receipt(home: Path) -> None:
    queue = eq.open_erasure_queue(home)
    request = queue.create_request(subject_id=GOOD)
    with pytest.raises(eq.ErasureQueueError, match="receipt"):
        queue.finalize(request.request_id, state=eq.STATE_COMPLETED, receipt=None)
    assert queue.get(request.request_id) == request
    queue.close()
