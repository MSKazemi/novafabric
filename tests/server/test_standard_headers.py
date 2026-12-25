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

"""Numbered event streams resume where a standard client left off, and 401 names a scheme."""

from __future__ import annotations

import asyncio
from collections import deque
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.event_ids import next_event_index  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.challenge import bearer_challenge, step_up_challenge  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

LOCAL = "local-admin-" + "token-for-tests-0123456789"
REPLAY = "resumed-replay"


@pytest.fixture()
def events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Reads the events of a finished replay that logged three: ids 0, 1 and 2."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setitem(replays._EVENTS, REPLAY, [{"event": "progress", "n": n} for n in range(3)])
    monkeypatch.setattr(replays, "_FINISHED", deque([REPLAY]))
    store = replays._jobs()
    store.enqueue("replay", {"run_id": "run-1", "mode": "dry_run"}, job_id=REPLAY)
    store.cancel(REPLAY)
    config = ServerConfig(local_token=LOCAL, db_path=str(tmp_path / "registry.db"))
    client = TestClient(create_app(config), headers={"Authorization": f"Bearer {LOCAL}"})

    def read(header: str | None = None, query: str | None = None, status: int = 200) -> str:
        answer = client.get(
            f"/v0/replays/{REPLAY}/events",
            headers={} if header is None else {"Last-Event-ID": header},
            params={} if query is None else {"Last-Event-ID": query},
        )
        assert answer.status_code == status
        return answer.text

    return read


def _ids(stream: str) -> list[str]:
    return [line[4:] for line in stream.splitlines() if line.startswith("id: ")]


def test_a_client_that_echoes_the_last_id_gets_only_what_it_missed(events: Any) -> None:
    whole = events()
    assert _ids(whole) == ["0", "1", "2", "end"]
    assert whole.endswith(f'data: {{"event": "cancelled", "replay_id": "{REPLAY}"}}\n\n')
    assert _ids(events(header="0")) == ["1", "2", "end"]


def test_a_client_that_has_every_event_is_told_to_stop(
    events: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser reconnects whenever a stream ends, unless the answer is 204."""
    assert events(header="2", status=204) == ""
    assert events(query="2", status=204) == ""

    assert events(header="end", status=204) == ""
    assert events(header="end", query="0", status=204) == ""

    final = f'id: end\ndata: {{"event": "cancelled", "replay_id": "{REPLAY}"}}\n\n'
    # Its job has ended, but its thread may still log an event.
    monkeypatch.setattr(replays, "_FINISHED", deque())
    assert events(header="2") == final
    # The log is gone, for example after a restart.
    monkeypatch.setattr(replays, "_FINISHED", deque([REPLAY]))
    monkeypatch.delitem(replays._EVENTS, REPLAY)
    assert events(header="2") == final


def _follow(client: TestClient, replay_id: str, last_id: str | None) -> list[str]:
    """The streams a standard client is sent: it reconnects with the last id it saw, until 204."""
    streams: list[str] = []
    for _ in range(4):
        headers = {} if last_id is None else {"Last-Event-ID": last_id}
        answer = client.get(f"/v0/replays/{replay_id}/events", headers=headers)
        if answer.status_code == 204:
            return streams
        assert answer.status_code == 200
        streams.append(answer.text)
        for line in answer.text.splitlines():
            if line.startswith("id: "):
                last_id = line[4:]
    raise AssertionError(f"still reconnecting after {streams}")


def _ended_replay(status: str) -> str:
    """A stored replay that ended as *status*, with no event log in this process."""
    store = replays._jobs()
    replay_id = f"ended-{status}"
    store.enqueue("replay", {"run_id": "run-1", "mode": "dry_run"}, job_id=replay_id)
    if status == "cancelled":
        store.cancel(replay_id)
    else:
        assert store.claim_job(replay_id, "gone-worker", lease_seconds=60) is not None
        if status == "completed":
            store.finish(replay_id, "gone-worker", {})
        else:
            store.fail(replay_id, "gone-worker", "replay failed")
    return replay_id


@pytest.fixture()
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    config = ServerConfig(local_token=LOCAL, db_path=str(tmp_path / "registry.db"))
    return TestClient(create_app(config), headers={"Authorization": f"Bearer {LOCAL}"})


@pytest.mark.parametrize("last_id", [None, "2", "abc"])
@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_a_replay_with_no_event_log_is_sent_its_final_state_once(
    server: TestClient, status: str, last_id: str | None
) -> None:
    """After a restart, or on another worker. "2" may be an id from before it."""
    replay_id = _ended_replay(status)

    streams = _follow(server, replay_id, last_id)

    assert len(streams) == 1
    assert f'data: {{"event": "{status}", "replay_id": "{replay_id}"}}\n\n' in streams[0]


def test_an_ended_replay_whose_runner_still_works_is_not_followed_again(
    server: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled replay's thread runs on, so its log is not retired yet."""
    replay_id = _ended_replay("cancelled")
    monkeypatch.setitem(replays._EVENTS, replay_id, [{"event": "progress"}])

    assert len(_follow(server, replay_id, None)) == 1


def test_the_query_parameter_wins_over_the_header(events: Any) -> None:
    assert _ids(events(query="1")) == ["2", "end"]
    assert _ids(events(header="2", query="0")) == ["1", "2", "end"]


@pytest.mark.parametrize("unknown", ["3", "-2", "abc", "", "1_0", "9" * 5000])
def test_an_id_this_stream_did_not_send_starts_it_again(events: Any, unknown: str) -> None:
    assert _ids(events(header=unknown)) == ["0", "1", "2", "end"]
    assert _ids(events(query=unknown)) == ["0", "1", "2", "end"]


def test_only_a_plain_number_is_an_event_id() -> None:
    assert next_event_index("7") == 8
    for other in (None, "", "-1", "+1", " 1", "1.0", "\u0663", "9" * 19):
        assert next_event_index(other) == 0


@pytest.mark.parametrize(
    ("sent", "first"), [(None, 1), ("6", 7), ("-5", 1), ("abc", 1), ("9" * 4300, 1)]
)
def test_the_metrics_stream_goes_on_numbering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: str | None, first: int
) -> None:
    pytest.importorskip("duckdb")
    pytest.importorskip("pyarrow")
    from novafabric.serve.app import create_app as create_serve_app
    from novafabric.serve.stream_auth import StreamCredential

    monkeypatch.setenv("NOVA_DASHBOARD_DUCKDB_PATH", str(tmp_path / "topology.duckdb"))
    (tmp_path / "runs").mkdir()
    app = create_serve_app(
        token=LOCAL,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        topology_enabled=True,
    )
    endpoint = next(
        r.endpoint for r in app.routes if getattr(r, "path", "") == "/metrics/stream"
    )
    headers = [] if sent is None else [(b"last-event-id", sent.encode())]

    async def first_event() -> str:
        async def receive() -> dict[str, Any]:
            await asyncio.sleep(60)
            return {}

        request = Request({"type": "http", "headers": headers, "app": app}, receive)
        answer = await endpoint(request, StreamCredential(None, "test"))
        body = answer.body_iterator
        try:
            return str(await anext(body))
        finally:
            await body.aclose()

    assert asyncio.run(first_event()).startswith(f"id: {first}\ndata: ")


def _request(authorization: str | None) -> Request:
    headers = [] if authorization is None else [(b"authorization", authorization.encode())]
    return Request({"type": "http", "headers": headers})


def test_a_challenge_says_whether_a_token_was_refused() -> None:
    plain = {"WWW-Authenticate": 'Bearer realm="nova-server"'}
    assert bearer_challenge(_request(None)) == plain
    assert bearer_challenge(_request("Basic eDp5")) == plain
    assert bearer_challenge(_request("bearer x"), realm="r") == {
        "WWW-Authenticate": 'Bearer realm="r", error="invalid_token"'
    }
    assert 'error="insufficient_user_authentication", max_age="300"' in (
        step_up_challenge(300)["WWW-Authenticate"]
    )
