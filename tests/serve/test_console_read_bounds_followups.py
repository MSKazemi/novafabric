"""Four bounds of the console reads that were looser than the rest of them.

A damaged stored record stays out of the server log, an oversized job row and an
oversized ``capsule.yaml`` are refused before they are loaded, and an operation that
checks a seal declares the seal log it reads.
"""

# The fixtures of the registry tests are imported, and a test names them as arguments.
# ruff: noqa: F811

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.jobs.store import default_jobs_db_path  # noqa: E402
from novafabric.serve import capsule_access  # noqa: E402
from novafabric.serve.console_read import MAX_RESPONSE_BYTES, OPERATIONS  # noqa: E402
from serve.test_console_read import (  # noqa: E402, F401
    JOB,
    _client,
    _damage,
    _post,
    client,
    home,
)

#: Only in damaged records.
MARKER = "stored-4c9d1a"


@pytest.mark.parametrize(
    "stored",
    [
        json.dumps({MARKER: 1}),
        json.dumps({"item_id": MARKER, "state": MARKER}),
        "{" + MARKER,
    ],
    ids=["unknown-key", "bad-value", "not-json"],
)
def test_a_damaged_queue_item_is_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture, stored: str
) -> None:
    _damage("UPDATE annotation_items SET item_json = ?", stored)

    with caplog.at_level(logging.DEBUG):
        response = _post(client, "annotate.queue.show")

    assert response.status_code == 422, response.text
    assert MARKER not in response.text
    assert MARKER not in caplog.text
    # What went wrong and where is still there for the operator.
    assert "annotate.queue.show" in caplog.text
    assert "Error" in caplog.text


def test_a_job_row_over_the_size_limit_is_refused_before_it_is_loaded(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.jobs import readonly

    path = default_jobs_db_path()
    size = MAX_RESPONSE_BYTES + 1
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "UPDATE jobs SET error = ? WHERE job_id = ?", ("x" * size, JOB)
        ).rowcount
    conn.close()
    loaded: list[str] = []
    real = readonly._row_to_job

    def seen(row: sqlite3.Row) -> Any:
        loaded.append(row["job_id"])
        return real(row)

    monkeypatch.setattr(readonly, "_row_to_job", seen)

    response = _post(client, "jobs.status")

    assert response.status_code == 413, response.text
    assert loaded == []


@pytest.fixture()
def ten_byte_manifests(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The ``capsule.yaml`` limit of this request is ten bytes."""
    monkeypatch.setattr(capsule_access, "manifest_limits", lambda: (10**6, 100, 10))
    yield


@pytest.mark.parametrize("op_id", ["comment.list", "eval.score.list"])
def test_a_manifest_over_the_read_limit_is_413(
    client: TestClient, ten_byte_manifests: None, op_id: str
) -> None:
    response = _post(client, op_id)

    assert response.status_code == 413, response.text
    assert "capsule.yaml" in response.json()["detail"]


def test_comments_of_an_asset_need_no_manifest(
    client: TestClient, ten_byte_manifests: None
) -> None:
    response = _post(client, "comment.list", {"subject": "asset://prompt/triage@1"})

    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "op_id",
    [
        "comment.list",
        "eval.score.list",
        "media.list",
        "provenance.show",
        "provenance.verify",
        "provenance.watermark.show",
        "memory.trace",
        "energy.verify",
    ],
)
def test_an_operation_that_checks_a_seal_declares_the_seal_log(op_id: str) -> None:
    assert "seal_log" in OPERATIONS[op_id].stores


def test_a_damaged_session_record_is_not_quoted_in_the_log(
    client: TestClient, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = home / "nova" / "sessions" / ("0" * 26)
    broken.mkdir(parents=True)
    (broken / "session.json").write_text(json.dumps({"session_id": MARKER}), encoding="utf-8")

    with caplog.at_level(logging.DEBUG):
        response = _post(client, "session.list")

    assert response.status_code == 200, response.text
    assert MARKER not in response.text
    assert MARKER not in caplog.text
    assert "unreadable session manifest" in caplog.text
