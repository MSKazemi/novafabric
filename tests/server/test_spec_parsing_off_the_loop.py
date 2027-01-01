"""``POST /v0/assets`` parses its spec off the event loop, one at a time.

PyYAML takes seconds for each MiB, so parsing on the loop stops every other request of
the server. The registry transaction stays on the loop, where the other writes are.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.registry import service  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.spec import validator  # noqa: E402


def _spec(name: str) -> str:
    return (
        'novafabric_spec_version: "1"\nasset_type: prompt\n'
        f'name: {name}\nversion: "1.0.0"\nstatus: development\n'
        'spec:\n  template: "Analyze this input."\n'
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    config = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    with TestClient(create_app(config)) as c:
        yield c


def _register(client: TestClient, name: str) -> Any:
    return client.post("/v0/assets", json={"spec_yaml": _spec(name)})


@pytest.mark.parametrize(
    ("module", "function"),
    [(validator, "validate_spec"), (service, "prepare_registration")],
    ids=["parse", "prepare"],
)
def test_the_slow_work_is_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, module: Any, function: str
) -> None:
    real: Callable[..., Any] = getattr(module, function)
    on_the_loop: list[bool] = []

    def watched(*args: Any, **kwargs: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_the_loop.append(False)
        else:
            on_the_loop.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, function, watched)

    answer = _register(client, "one-prompt")

    assert answer.status_code == 201, answer.text
    assert on_the_loop == [False]


def test_a_registration_records_no_commit_of_the_server_directory(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "get_head_sha", lambda: "0" * 40)

    answer = _register(client, "no-commit")

    assert answer.status_code == 201, answer.text
    assert answer.json()["git_commit_sha"] is None


def test_a_spec_with_too_many_dependencies_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(validator, "MAX_HTTP_DEPENDENCIES", 2)
    spec = _spec("many") + 'dependencies: ["a@1.0.0", "b@1.0.0", "c@1.0.0"]\n'

    answer = client.post("/v0/assets", json={"spec_yaml": spec})

    assert answer.status_code == 422, answer.text
    assert "at most 2" in answer.text
    assert client.get("/v0/assets").json()["total"] == 0


def test_one_spec_is_parsed_at_a_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each parse of a large spec holds much memory, so they must not add up.
    real = validator.validate_spec
    lock = threading.Lock()
    now = [0]
    most = [0]

    def slow(path: Path) -> Any:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.2)
        with lock:
            now[0] -= 1
        return real(path)

    monkeypatch.setattr(validator, "validate_spec", slow)

    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(lambda n: _register(client, f"prompt-{n}"), range(3)))

    assert [a.status_code for a in answers] == [201, 201, 201]
    assert most == [1]


def test_a_refused_spec_is_still_answered_with_why(client: TestClient) -> None:
    answer = client.post("/v0/assets", json={"spec_yaml": "asset_type: [unclosed"})

    assert answer.status_code == 422, answer.text
    assert "spec validation failed: YAML parse error" in answer.text


def test_a_promotion_made_during_a_registration_waits_for_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A spec may declare any number of dependencies, and they are written in one
    # transaction. A promotion that ran beside it on the event loop waited for SQLite's
    # busy timeout of 5 s, with every other request, and failed with "database is locked".
    first = _register(client, "first-prompt").json()
    url = f"/v0/assets/{first['id']}/promote"
    # A first promotion imports what one needs, which can outlast the wait for the lock.
    assert client.put(url, json={"to_status": "validated"}).status_code == 200
    real = service._record_declared_deps
    writing, answered = threading.Event(), threading.Event()

    def slow(*args: Any) -> None:
        writing.set()
        answered.wait(8)  # longer than the busy timeout, unless the promotion is answered
        real(*args)

    monkeypatch.setattr(service, "_record_declared_deps", slow)

    with ThreadPoolExecutor(1) as pool:
        registration = pool.submit(_register, client, "second-prompt")
        assert writing.wait(30)
        try:
            promotion = client.put(url, json={"to_status": "staging"})
        finally:
            answered.set()

    assert registration.result().status_code == 201
    assert promotion.status_code == 200, promotion.text
