# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""``nova pii erasure-queue list`` and its read-only reader (ADR-0210 P2, experimental).

Pins: the database is opened read-only and never created; an absent queue is
reported as absent, an unreadable one fails (exit 1) and is never an empty list;
a list cut short says so; subjects appear only as a SHA-256 prefix, and the JSON
leaves out the receipt body that carries the plaintext subject.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.pii import erasure_queue as eq

runner = CliRunner()

ALICE = "alice-list-test@example.com"
BOB = "bob-list-test@example.com"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "nova-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return home


def _seed(home: Path) -> dict[str, str]:
    """Three requests: ALICE completed (receipt names her), ALICE failed, BOB pending."""
    queue = eq.open_erasure_queue(home)
    try:
        done = queue.create_request(subject_id=ALICE)
        queue.finalize(
            done.request_id, state=eq.STATE_COMPLETED,
            receipt={"kind": "erasure", "subject_id": ALICE},
        )
        failed = queue.create_request(subject_id=ALICE)
        queue.finalize(
            failed.request_id, state=eq.STATE_FAILED,
            receipt={"kind": "error"}, error_class="RuntimeError", error_detail="boom",
        )
        pending = queue.create_request(subject_id=BOB)
    finally:
        queue.close()
    return {
        "completed": done.request_id,
        "failed": failed.request_id,
        "pending": pending.request_id,
    }


def _invoke(*args: str) -> Result:
    return runner.invoke(app, ["pii", "erasure-queue", "list", *args])


# --------------------------------------------------------------------------- reader


class TestReader:
    def test_rows_come_back_newest_first(self, home: Path) -> None:
        ids = _seed(home)
        records, truncated, _ = eq.read_erasure_requests(eq.erasure_db_path(home))
        assert [r.request_id for r in records] == sorted(ids.values(), reverse=True)
        assert truncated is False

    def test_subject_and_state_filters(self, home: Path) -> None:
        ids = _seed(home)
        db = eq.erasure_db_path(home)
        alice, _, _ = eq.read_erasure_requests(db, subject_id=ALICE)
        assert {r.request_id for r in alice} == {ids["completed"], ids["failed"]}
        failed, _, _ = eq.read_erasure_requests(db, state=eq.STATE_FAILED)
        assert [r.request_id for r in failed] == [ids["failed"]]
        both, _, _ = eq.read_erasure_requests(db, subject_id=BOB, state=eq.STATE_FAILED)
        assert both == []

    def test_a_list_cut_short_says_so(self, home: Path) -> None:
        _seed(home)
        db = eq.erasure_db_path(home)
        two, truncated, _ = eq.read_erasure_requests(db, limit=2)
        assert len(two) == 2 and truncated is True
        three, truncated, _ = eq.read_erasure_requests(db, limit=3)
        assert len(three) == 3 and truncated is False

    @pytest.mark.parametrize("limit", [0, -1, eq.MAX_LIST_LIMIT + 1])
    def test_a_limit_out_of_range_is_refused(self, home: Path, limit: int) -> None:
        _seed(home)
        with pytest.raises(ValueError, match="limit"):
            eq.read_erasure_requests(eq.erasure_db_path(home), limit=limit)

    def test_it_never_creates_the_database(self, tmp_path: Path) -> None:
        db = tmp_path / "erasure.db"
        with pytest.raises(eq.ErasureQueueUnreadable):
            eq.read_erasure_requests(db)
        assert not db.exists()

    def test_it_does_not_write_an_existing_database(self, home: Path) -> None:
        _seed(home)
        db = eq.erasure_db_path(home)
        before = db.read_bytes()
        eq.read_erasure_requests(db)
        assert db.read_bytes() == before

    def test_it_reads_while_a_writer_holds_the_queue_open(self, home: Path) -> None:
        queue = eq.open_erasure_queue(home)
        try:
            created = queue.create_request(subject_id=BOB)
            records, _, _ = eq.read_erasure_requests(eq.erasure_db_path(home))
        finally:
            queue.close()
        assert [r.request_id for r in records] == [created.request_id]

    def test_a_file_that_is_not_a_database_is_unreadable(self, tmp_path: Path) -> None:
        db = tmp_path / "erasure.db"
        db.write_bytes(b"this is not sqlite\n" * 64)
        with pytest.raises(eq.ErasureQueueUnreadable, match="cannot read"):
            eq.read_erasure_requests(db)

    def test_a_database_without_the_table_is_unreadable(self, tmp_path: Path) -> None:
        db = tmp_path / "erasure.db"
        sqlite3.connect(db).close()  # an empty, valid SQLite file
        with pytest.raises(eq.ErasureQueueUnreadable, match="no such table"):
            eq.read_erasure_requests(db)

    def test_a_damaged_row_is_listed_as_unknown_and_names_no_subject(self, home: Path) -> None:
        _seed(home)
        db = eq.erasure_db_path(home)
        conn = sqlite3.connect(db)
        with conn:
            conn.execute("UPDATE erasure_requests SET capsule_ids = 'not json' "
                         "WHERE subject_id = ?", (BOB,))
        conn.close()
        listing = eq.read_erasure_requests(db)
        assert listing.unreadable == 1 and len(listing.requests) == 3
        [unknown] = [r for r in listing.requests if r.state == eq.STATE_UNKNOWN]
        assert BOB not in str(unknown) + str(unknown.api_view())


# --------------------------------------------------------------------------- CLI


class TestCli:
    def test_no_queue_is_reported_and_not_created(self, home: Path) -> None:
        result = _invoke()
        assert result.exit_code == 0, result.output
        assert "No erasure queue at" in result.output
        assert not eq.erasure_db_path(home).exists()

    def test_no_queue_as_json(self, home: Path) -> None:
        result = _invoke("--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["queue"] == "absent"
        assert doc["requests"] == [] and doc["count"] == 0 and doc["truncated"] is False
        assert not eq.erasure_db_path(home).exists()

    def test_json_lists_rows_without_plaintext_subjects(self, home: Path) -> None:
        ids = _seed(home)
        result = _invoke("--json")
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        assert doc["queue"] == "present" and doc["count"] == 3
        assert [r["request_id"] for r in doc["requests"]] == sorted(ids.values(), reverse=True)
        for row in doc["requests"]:
            assert "receipt" not in row
            assert "subject_id" not in row
            assert len(row["subject_sha256"]) == 64
        completed = next(r for r in doc["requests"] if r["request_id"] == ids["completed"])
        assert completed["state"] == eq.STATE_COMPLETED
        assert completed["receipt_sha256"]
        # The completed receipt names ALICE; neither subject reaches the output.
        assert ALICE not in result.output and BOB not in result.output

    def test_state_filter(self, home: Path) -> None:
        ids = _seed(home)
        result = _invoke("--state", "FAILED", "--json")
        assert result.exit_code == 0, result.output
        rows = json.loads(result.stdout)["requests"]
        assert [r["request_id"] for r in rows] == [ids["failed"]]
        assert rows[0]["error_class"] == "RuntimeError"

    def test_an_unknown_state_is_a_usage_error(self, home: Path) -> None:
        _seed(home)
        result = _invoke("--state", "DONE")
        assert result.exit_code == 2

    def test_subject_filter_is_never_echoed(self, home: Path) -> None:
        ids = _seed(home)
        result = _invoke("--subject", BOB, "--json")
        assert result.exit_code == 0, result.output
        rows = json.loads(result.stdout)["requests"]
        assert [r["request_id"] for r in rows] == [ids["pending"]]
        assert BOB not in result.output

    def test_table_output_shows_no_plaintext_subject(self, home: Path) -> None:
        _seed(home)
        result = _invoke()
        assert result.exit_code == 0, result.output
        assert "No matching" not in result.output
        assert ALICE not in result.output and BOB not in result.output

    def test_no_match_is_said_plainly(self, home: Path) -> None:
        _seed(home)
        result = _invoke("--state", "HELD")
        assert result.exit_code == 0, result.output
        assert "No matching erasure requests" in result.output

    def test_a_cut_short_table_says_so(self, home: Path) -> None:
        _seed(home)
        result = _invoke("--limit", "1")
        assert result.exit_code == 0, result.output
        assert "more requests match" in result.output

    def test_a_cut_short_json_says_so(self, home: Path) -> None:
        _seed(home)
        result = _invoke("--limit", "2", "--json")
        doc = json.loads(result.stdout)
        assert doc["count"] == 2 and doc["truncated"] is True

    @pytest.mark.parametrize("limit", ["0", str(eq.MAX_LIST_LIMIT + 1)])
    def test_a_limit_out_of_range_is_a_usage_error(self, home: Path, limit: str) -> None:
        result = _invoke("--limit", limit)
        assert result.exit_code == 2

    def test_an_unreadable_queue_fails_and_is_not_empty(self, home: Path) -> None:
        home.mkdir(parents=True)
        eq.erasure_db_path(home).write_bytes(b"not a database\n" * 64)
        result = _invoke("--json")
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback
        assert "cannot read" in result.output
        assert result.stdout.strip() == ""  # no JSON document claiming zero requests

    def test_help_smoke(self) -> None:
        result = runner.invoke(app, ["pii", "erasure-queue", "--help"])
        assert result.exit_code == 0
        assert "list" in result.output
