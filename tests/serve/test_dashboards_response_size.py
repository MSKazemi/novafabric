"""``validate`` and ``apply`` answer with a bounded size, whatever the document's shape.

The stored form is indented, so its size depends on how the document is nested
and not only on how long it is. It has its own cap; the error text does too.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.dashboards import load_dashboard, load_widget  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
VALIDATE = "/api/dashboards/validate"
APPLY = "/api/dashboards/apply"
MIB = 1024 * 1024
CAP = 2 * MIB
#: ``normalized`` and ``existing``, JSON-escaped, plus the rest of the verdict.
RESPONSE_CEILING = 6 * MIB


def _widget(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "w1",
        "title": "Runs",
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": {"chart": "bar"},
    }
    doc.update(overrides)
    return doc


def _nested(depth: int, items: list[Any]) -> Any:
    value: Any = items
    for _ in range(depth - 1):
        value = [value]
    return value


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    return home / "dashboards"


@pytest.fixture
def client(tmp_path: Path, root: Path) -> Iterator[TestClient]:
    (tmp_path / "runs").mkdir()
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def _send(client: TestClient, path: str, document: Any) -> Any:
    text = json.dumps(document, separators=(",", ":"))
    return client.post(path, json={"text": text}, headers=H)


#: Small requests whose indented form is very large.
WIDE_DEEP = _widget(x=_nested(400, [1] * 50_000))


@pytest.mark.parametrize("document", [WIDE_DEEP, _widget(x=[_nested(400, [1])] * 100)])
@pytest.mark.parametrize("path", [VALIDATE, APPLY])
def test_a_document_whose_stored_form_is_too_large_is_refused(
    client: TestClient, root: Path, path: str, document: dict[str, Any]
) -> None:
    response = _send(client, path, document)
    assert len(response.content) < 4096, len(response.content)
    body = response.json()
    assert response.status_code == (200 if path == VALIDATE else 422)
    reason = body["error"] if path == VALIDATE else body["detail"]
    assert "2097152-byte" in reason
    assert not root.exists()


def _stored(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_the_cap_counts_bytes_not_characters(client: TestClient) -> None:
    wide = "é" * 8000
    one, two = (len(_stored(_widget(x=_nested(8, [1] * n + [wide])))) for n in (1, 2))
    items = (CAP - 4000 - one) // (two - one)
    document = _widget(x=_nested(8, [1] * items + [wide]))
    stored = _stored(document)
    assert len(stored) < CAP < len(stored.encode())
    assert "2097152-byte" in _send(client, VALIDATE, document).json()["error"]


@pytest.mark.parametrize(
    "document",
    [
        _widget(),
        _widget(notes="é☃ " * 2000, future={"a": [1, 2, {"b": None}]}, description="d" * 2000),
        _widget(x=[1] * 100_000),
        {
            "$novafabricDashboard": True,
            "version": 1,
            "id": "ops",
            "title": "Ops",
            "widgets": [
                {"widget": f"w{i}", "position": {"x": i % 12, "y": i, "w": 1, "h": 1}}
                for i in range(100)
            ],
        },
    ],
    ids=["widget", "unknown-fields", "long-array", "dashboard-100"],
)
def test_a_document_inside_the_cap_is_answered(
    client: TestClient, root: Path, document: dict[str, Any]
) -> None:
    load = load_dashboard if "$novafabricDashboard" in document else load_widget
    expected = load(document).to_json()
    verdict = _send(client, VALIDATE, document).json()
    assert verdict["ok"] is True, verdict.get("error")
    assert verdict["normalized"] == expected
    assert verdict["proposed_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert _send(client, APPLY, document).json()["changed"] is True
    assert [p.read_text(encoding="utf-8") for p in root.iterdir()] == [expected]
    again = _send(client, VALIDATE, document).json()
    assert (again["action"], again["existing"]) == ("unchanged", expected)


def test_a_stored_file_over_the_cap_is_described_not_returned(
    client: TestClient, root: Path
) -> None:
    root.mkdir(parents=True)
    stored = json.dumps(_widget(x="a" * (3 * MIB)))
    (root / "w1.widget.json").write_text(stored, encoding="utf-8")
    response = _send(client, VALIDATE, _widget())
    assert len(response.content) < 8192
    verdict = response.json()
    assert (verdict["ok"], verdict["action"], verdict["existing"]) == (True, "update", None)
    assert verdict["current_sha256"] == hashlib.sha256(stored.encode()).hexdigest()
    assert "not shown" in verdict["warnings"][0]
    # The preview's digest still lets the file be replaced.
    body = {"document": _widget(), "base_sha256": verdict["current_sha256"]}
    assert client.post(APPLY, json=body, headers=H).json()["changed"] is True


def test_a_large_built_in_file_is_still_read_only(client: TestClient, root: Path) -> None:
    root.mkdir(parents=True)
    (root / "w1.widget.json").write_text(
        json.dumps(_widget(builtin=True, x="a" * (3 * MIB))), encoding="utf-8"
    )
    verdict = _send(client, VALIDATE, _widget()).json()
    assert verdict["ok"] is False and "built-in" in verdict["error"]


@pytest.mark.parametrize(
    "document",
    [
        _widget(title=["\x01" * 100] * 300),
        _widget(query={"select": ["x" * 200_000]}),
        _widget(presentation={"chart": "z" * 200_000}),
    ],
    ids=["schema-type", "query-dsl", "schema-enum"],
)
@pytest.mark.parametrize("path", [VALIDATE, APPLY])
def test_an_error_that_quotes_the_document_is_shortened(
    client: TestClient, path: str, document: dict[str, Any]
) -> None:
    response = _send(client, path, document)
    assert len(response.content) < 4096, len(response.content)
    reason = response.json()["error" if path == VALIDATE else "detail"]
    assert "characters omitted" in reason


def test_a_short_error_is_not_touched(client: TestClient) -> None:
    reason = _send(client, VALIDATE, _widget(presentation={"chart": "pie"})).json()["error"]
    assert reason == (
        "widget is invalid at presentation/chart: 'pie' is not one of "
        "['line', 'bar', 'area', 'table', 'stat']"
    )
