"""What somebody wrote in a dashboard or widget file, by the scope that asks."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.reader_text import clean_record  # noqa: E402

TOKEN = "server-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:4321"}
ADMIN = {**HOST, "Authorization": f"Bearer {TOKEN}"}
EMAIL = "erin@example.com"
KEY = "sk-" + "proj-" + "Ab3dEf6hIj9k" * 4
PRIVATE = (EMAIL, KEY)


def _widget(widget_id: str, **more: Any) -> dict[str, Any]:
    return {
        "$novafabricWidget": True,
        "version": 1,
        "id": widget_id,
        "title": f"Widget {widget_id}",
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": {"chart": "bar"},
        **more,
    }


def _private_widget() -> dict[str, Any]:
    query = {"select": ["count()"], "where": [f'asset = "{EMAIL}"'], "since": "3650d"}
    return _widget("mine", title=f"runs of {EMAIL}", description=f"key {KEY}", query=query)


def _dashboard(dashboard_id: str, widget_id: str, **more: Any) -> dict[str, Any]:
    return {
        "$novafabricDashboard": True,
        "version": 1,
        "id": dashboard_id,
        "title": f"Dashboard {dashboard_id}",
        "widgets": [{"widget": widget_id}],
        **more,
    }


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "dashboards").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    root = home / "dashboards"
    _write(root, "mine.widget.json", _private_widget())
    _write(root, "plain.widget.json", _widget("plain"))
    _write(root, "team.dashboard.json", _dashboard("team", "mine", description=f"ask {EMAIL}"))
    return root


@pytest.fixture
def client(tmp_path: Path, root: Path) -> Iterator[TestClient]:
    (tmp_path / "runs").mkdir()
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def _write(root: Path, name: str, document: dict[str, Any]) -> Path:
    path = root / name
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _issued(scope: str) -> dict[str, str]:
    secret = f"issued-{scope}-" + "k" * 20
    token_store.issue(f"test-{scope}", secret, scope)
    return {**HOST, "Authorization": f"Bearer {secret}"}


_READS = (
    "/api/dashboards",
    "/api/dashboards/team",
    "/api/dashboard-widgets/mine/data",
)
_EXPORTS = ("/api/dashboards/team/export", "/api/dashboard-widgets/mine/export")


@pytest.mark.parametrize("scope", ["read", "operate", "audit"])
@pytest.mark.parametrize("path", _READS)
def test_below_admin_an_answer_is_cleaned(client: TestClient, scope: str, path: str) -> None:
    answer = client.get(path, headers=_issued(scope))

    assert answer.status_code == 200, answer.text
    for never in PRIVATE:
        assert never not in answer.text


def test_admin_is_answered_as_stored(client: TestClient) -> None:
    detail = client.get("/api/dashboards/team", headers=ADMIN).json()

    assert detail["dashboard"]["description"] == f"ask {EMAIL}"
    assert detail["widgets"][0]["definition"]["description"] == f"key {KEY}"


def test_below_admin_a_cleaned_command_is_not_offered(client: TestClient) -> None:
    answer = client.get("/api/dashboard-widgets/mine/data", headers=_issued("read"))

    assert answer.json()["cli_equivalent"] == "[REDACTED]"


@pytest.mark.parametrize("scope", ["read", "audit"])
@pytest.mark.parametrize("path", _EXPORTS)
def test_a_read_token_gets_no_export_of_private_text(
    client: TestClient, scope: str, path: str
) -> None:
    answer = client.get(path, headers=_issued(scope))

    assert answer.status_code == 403, answer.text
    for never in PRIVATE:
        assert never not in answer.text


def test_a_read_token_exports_a_file_the_cleaning_leaves(
    client: TestClient, root: Path
) -> None:
    answer = client.get("/api/dashboard-widgets/plain/export", headers=_issued("read"))

    assert answer.status_code == 200, answer.text
    assert json.loads(answer.content) == _widget("plain")


@pytest.mark.parametrize("path", _EXPORTS)
def test_an_operate_token_exports_the_stored_file(client: TestClient, path: str) -> None:
    answer = client.get(path, headers=_issued("operate"))

    assert answer.status_code == 200, answer.text
    assert EMAIL in answer.text


def _preview(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    answer = client.post(
        "/api/dashboards/validate", headers=headers, json={"document": _widget("mine")}
    )
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_a_read_token_gets_no_preview_of_private_text(client: TestClient) -> None:
    verdict = _preview(client, _issued("read"))

    assert (verdict["existing"], verdict["current_sha256"]) == (None, None)
    assert verdict["action"] == "update"
    for never in PRIVATE:
        assert never not in json.dumps(verdict)


def test_an_operate_token_is_shown_what_it_would_replace(client: TestClient) -> None:
    verdict = _preview(client, _issued("operate"))

    assert EMAIL in verdict["existing"]
    assert verdict["current_sha256"]


def test_a_value_hidden_by_a_repeated_key_is_not_previewed(
    client: TestClient, root: Path
) -> None:
    stored = json.dumps(_widget("mine"))
    (root / "mine.widget.json").write_text(
        f'{{"description": "{EMAIL}", "description": "plain", ' + stored[1:], encoding="utf-8"
    )

    verdict = _preview(client, _issued("read"))

    assert verdict["existing"] is None
    assert EMAIL not in json.dumps(verdict)


def test_below_admin_the_reason_of_a_refused_file_is_cleaned(
    client: TestClient, root: Path
) -> None:
    _write(root, "odd.widget.json", _widget("odd", presentation={"chart": EMAIL}))

    listed = client.get("/api/dashboards", headers=_issued("read"))
    export = client.get("/api/dashboard-widgets/odd/export", headers=_issued("operate"))

    assert [f["file"] for f in listed.json()["invalid_files"]] == ["odd.widget.json"]
    assert EMAIL not in listed.text
    assert export.status_code == 422
    assert EMAIL not in export.text


def test_values_that_the_cleaning_makes_alike_stay_two_groups() -> None:
    from novafabric.serve.routers.dashboards import _tell_apart  # noqa: PLC0415

    paths = ["/home/erin/a/run.py", "/home/erin/b/run.py", "/home/erin/a/run.py"]
    stored = {
        "query": {"group_by": ["asset", "status"]},
        "columns": ["asset", "status", "count()"],
        "rows": [
            {"asset": path, "status": status, "count()": 1}
            for path, status in zip(paths, ("ok", "ok", "failed"), strict=True)
        ],
    }
    shown = clean_record(stored)
    _tell_apart(stored, shown)

    first, other, again = (row["asset"] for row in shown["rows"])
    assert other == f"{first} (2)"
    assert again == first
    assert [row["status"] for row in shown["rows"]] == ["ok", "ok", "failed"]
    assert "erin" not in str(shown["rows"])


def test_the_widget_answer_numbers_the_groups_the_cleaning_makes_alike(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_query(plan: Any, capsule_dir: Path, **_: Any) -> dict[str, Any]:
        return {
            "query": {"group_by": ["status"]},
            "columns": ["status", "count()"],
            "rows": [
                {"status": EMAIL, "count()": 1},
                {"status": "frank@example.com", "count()": 2},
            ],
            "truncated": False,
        }

    monkeypatch.setattr("novafabric.serve.routers.dashboards.run_query", fake_query)

    answer = client.get("/api/dashboard-widgets/plain/data", headers=_issued("read"))

    assert answer.status_code == 200, answer.text
    first, other = (row["status"] for row in answer.json()["rows"])
    assert other == f"{first} (2)"

