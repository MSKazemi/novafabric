"""The routes that take YAML parse it off the event loop, and one document at a time.

PyYAML takes seconds for each MiB, so parsing on the loop stops every other request of
the server. The registry transaction stays on the loop, where the other writes are.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.registry import service  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import query_panel  # noqa: E402
from novafabric.spec import validator  # noqa: E402

TOKEN = "spec-parsing-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
ROUTES: dict[str, tuple[str, dict[str, Any]]] = {
    "validate": ("/api/validate-spec", {}),
    "register": ("/api/assets", {"confirmed": True}),
    "register-from-yaml": ("/api/assets/register-from-yaml", {}),
}


def _spec(name: str) -> str:
    return (
        'novafabric_spec_version: "1"\nasset_type: prompt\n'
        f'name: {name}\nversion: "1.0.0"\nstatus: development\n'
        'spec:\n  template: "Analyze this input."\n'
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(
        capsule_dir=capsules, token=TOKEN, db_path=tmp_path / "registry.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def _post(client: TestClient, route: str, name: str) -> Any:
    path, extra = ROUTES[route]
    return client.post(path, headers=HEADERS, json={"spec_yaml": _spec(name), **extra})


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_the_spec_is_parsed_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    real = validator.validate_spec
    on_the_loop: list[bool] = []

    def watched(path: Path) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_the_loop.append(False)
        else:
            on_the_loop.append(True)
        return real(path)

    monkeypatch.setattr(validator, "validate_spec", watched)

    answer = _post(client, route, "one-prompt")

    assert answer.status_code == 200, answer.text
    assert answer.json()["ok"] is True, answer.text
    assert on_the_loop == [False]


def test_one_spec_is_parsed_at_a_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each parse of a large spec holds much memory, so they must not add up.
    real = validator.validate_spec
    lock = threading.Lock()
    now: list[int] = [0]
    most: list[int] = [0]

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
        answers = list(pool.map(lambda n: _post(client, "validate", f"prompt-{n}"), range(3)))

    assert [a.json()["valid"] for a in answers] == [True, True, True]
    assert most == [1]


def _on_the_loop(monkeypatch: pytest.MonkeyPatch, module: Any, function: str) -> list[bool]:
    """Where each call of *function* ran: ``True`` when it held the event loop."""
    real = getattr(module, function)
    seen: list[bool] = []

    def watched(*args: Any, **kwargs: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            seen.append(False)
        else:
            seen.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, function, watched)
    return seen


@pytest.mark.parametrize("route", ["register", "register-from-yaml"])
def test_the_registration_is_prepared_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    seen = _on_the_loop(monkeypatch, service, "prepare_registration")

    answer = _post(client, route, "one-prompt")

    assert answer.json()["ok"] is True, answer.text
    assert seen == [False]


@pytest.mark.parametrize("route", ["register", "register-from-yaml"])
def test_a_promotion_made_during_a_registration_waits_for_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    # A spec may declare any number of dependencies, and they are written in one
    # transaction. A promotion that ran beside it on the event loop waited for SQLite's
    # busy timeout of 5 s, with every other request, and failed with "database is locked".
    assert _post(client, "register", "first-prompt").json()["ok"] is True

    def promote(to_status: str) -> Any:
        return client.post(
            "/api/assets/first-prompt/1.0.0/promote",
            headers=HEADERS,
            json={"to_status": to_status, "actor": "tester", "confirmed": True},
        )

    # A first promotion imports what one needs, which can outlast the wait for the lock.
    assert promote("validated").status_code == 200
    real = service._record_declared_deps
    writing, answered = threading.Event(), threading.Event()

    def slow(*args: Any) -> None:
        writing.set()
        answered.wait(8)  # longer than the busy timeout, unless the promotion is answered
        real(*args)

    monkeypatch.setattr(service, "_record_declared_deps", slow)

    with ThreadPoolExecutor(1) as pool:
        registration = pool.submit(_post, client, route, "second-prompt")
        assert writing.wait(30)
        try:
            promotion = promote("staging")
        finally:
            answered.set()

    assert registration.result().json()["ok"] is True
    assert promotion.status_code == 200, promotion.text


@pytest.mark.parametrize(
    "q", ["select: [count()]", '{"select": ["count()"]}'], ids=["yaml", "json"]
)
def test_the_query_document_is_parsed_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, q: str
) -> None:
    seen = _on_the_loop(monkeypatch, query_panel, "_parse_query_document")

    answer = client.post("/api/query", headers=HEADERS, json={"q": q})

    assert answer.status_code == 200, answer.text
    assert seen == [False]


def test_a_refused_query_document_is_still_answered_with_why(client: TestClient) -> None:
    answer = client.post("/api/query", headers=HEADERS, json={"q": "select: [unclosed"})

    assert answer.status_code == 422, answer.text
    assert "not valid JSON/YAML" in answer.text


def test_an_over_long_role_subject_is_refused(client: TestClient) -> None:
    answer = client.post(
        "/api/admin/roles", headers=HEADERS, json={"subject": "a" * 1_025, "role": "reader"}
    )

    assert answer.status_code == 422, answer.text
    assert "at most 1,024 characters" in answer.text
