"""ADR-0232 D4 — a dashboard saved view *is* an ADR-0130 ``nova view``.

Acceptance criteria:

* saving from the dashboard writes a view file ``nova view`` reads — same
  directory, same envelope, validated by the same fail-closed parser;
* the stored query is the filter's own predicates (plus the status chip as a
  ``status`` predicate), the scope and the window; sort is advisory display;
* the CLI can run what the dashboard saved (``nova view run``);
* a view the CLI saved is offered back to the dashboard when the filter bar can
  express it, and listed with the reason when it cannot — never approximated;
* free-text search is not a query and is not saved; an invalid filter is a 422
  and writes nothing; an existing name is a 409 unless overwriting;
* writes are ``operate`` scope and audited; delete removes the file.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.views import list_views, load_view  # noqa: E402

TOKEN = "views-token-0123456789abcdef"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def views_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "views"
    monkeypatch.setenv("NOVAFABRIC_VIEWS_DIR", str(d))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    return d


@pytest.fixture
def client(tmp_path: Path, views_dir: Path) -> Iterator[TestClient]:
    base = tmp_path / "runs"
    base.mkdir()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    yield TestClient(app)


def _save(c: TestClient, **body: object) -> object:
    return c.post("/api/views", json=body, headers=AUTH_HEADERS)


def test_saving_writes_a_nova_view_the_cli_reads(client: TestClient, views_dir: Path) -> None:
    r = _save(
        client, name="Failing GPT runs", f="model:gpt-4o", status="error",
        scope="tree", since="2026-09-01", sort="oldest",
    )
    assert r.status_code == 200, r.text  # type: ignore[attr-defined]
    view = load_view("failing-gpt-runs", views_dir)
    assert view.query == {
        "select": ["count()"],
        "where": ["model = gpt-4o", "status = error"],
        "scope": "tree",
        "since": "2026-09-01",
    }
    assert view.tags == ["dashboard:runs"]
    assert view.display is not None and view.display.sort is not None
    assert (view.display.sort[0].field, view.display.sort[0].order) == ("created_at", "asc")
    assert (view.created_by or "").startswith("dashboard:")


def test_the_cli_runs_what_the_dashboard_saved(client: TestClient, views_dir: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.view import view_app

    _save(client, name="errors", f="status:error")
    result = CliRunner().invoke(view_app, ["show", "errors", "--views-dir", str(views_dir)])
    assert result.exit_code == 0, result.output
    assert "status = error" in result.output


def test_listing_round_trips_the_runs_view_state(client: TestClient) -> None:
    _save(client, name="mine", f='asset:"my agent" -model:gpt-4o', scope="root", sort="longest")
    body = client.get("/api/views", headers=AUTH_HEADERS).json()
    (view,) = body["views"]
    assert view["dashboard"] == {
        "f": 'asset:"my agent" -model:gpt-4o',
        "scope": "root",
        "since": "",
        "until": "",
        "status": "all",
        "sort": "longest",
    }
    assert view["cli_equivalent"] == "nova view run mine"
    assert view["view_hash"].startswith("sha256:")


def test_a_cli_view_the_bar_cannot_express_is_listed_with_the_reason(
    client: TestClient, views_dir: Path
) -> None:
    from novafabric.views import SavedView, save_view

    save_view(
        SavedView(
            view_id="two-models",
            name="two models",
            query={"select": ["count()"], "where": ["model IN (a, b)"]},
            created_at="2026-10-01T00:00:00Z",
        ),
        views_dir,
    )
    (view,) = client.get("/api/views", headers=AUTH_HEADERS).json()["views"]
    assert view["dashboard"] is None
    assert "nova view run two-models" in view["dashboard_unavailable_reason"]


def test_invalid_filter_is_422_and_writes_nothing(client: TestClient, views_dir: Path) -> None:
    r = _save(client, name="bad", f="cost:>0.5")
    assert r.status_code == 422  # type: ignore[attr-defined]
    assert list_views(views_dir) == ([], [])


def test_an_existing_name_is_409_unless_overwriting(client: TestClient, views_dir: Path) -> None:
    assert _save(client, name="dup", f="status:error").status_code == 200  # type: ignore[attr-defined]
    assert _save(client, name="dup", f="status:success").status_code == 409  # type: ignore[attr-defined]
    assert _save(client, name="dup", f="status:success", overwrite=True).status_code == 200  # type: ignore[attr-defined]
    assert load_view("dup", views_dir).query["where"] == ["status = success"]


def test_overwriting_a_view_a_hold_keeps_is_409(
    client: TestClient, views_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.retention.holds import place_hold

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    assert _save(client, name="kept", f="status:error").status_code == 200  # type: ignore[attr-defined]
    (views_dir / "capsule.yaml").write_text("run_id: r\n")  # the views lie in a capsule
    before = (views_dir / "kept.yaml").read_bytes()
    place_hold("other", "case 1", actor="t")
    r = _save(client, name="kept", f="status:success", overwrite=True)
    assert r.status_code == 409, r.text  # type: ignore[attr-defined]
    assert "legal hold" in r.json()["detail"]  # type: ignore[attr-defined]
    assert (views_dir / "kept.yaml").read_bytes() == before


def test_search_text_is_not_part_of_the_contract(client: TestClient) -> None:
    r = _save(client, name="with search", q="abc")
    # Unknown body keys are ignored by the model; nothing about `q` is stored.
    assert r.status_code == 200  # type: ignore[attr-defined]
    assert "q" not in r.json()["view"]["query"]  # type: ignore[attr-defined]


def test_delete_removes_the_file_and_both_writes_are_audited(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="gone soon", f="status:error")
    r = client.delete("/api/views/gone-soon", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert list_views(views_dir) == ([], [])
    assert client.delete("/api/views/gone-soon", headers=AUTH_HEADERS).status_code == 404
    actions = [rec["action"] for rec in audit.read_recent(10)]
    assert "view_save" in actions and "view_delete" in actions


def test_delete_by_another_views_name_is_404_and_deletes_nothing(
    client: TestClient, views_dir: Path
) -> None:
    # review misc-1-07: the route fell back to matching `name`, removed the wrong
    # view and audited `view:beta`.
    from novafabric.views import SavedView, save_view

    save_view(
        SavedView.model_validate({
            "view_id": "alpha", "name": "beta", "query": {"select": ["count()"]},
            "created_at": "2026-07-15T10:00:00Z",
        }),
        views_dir,
    )
    r = client.delete("/api/views/beta", headers=AUTH_HEADERS)
    assert r.status_code == 404
    assert (views_dir / "alpha.yaml").is_file()
    deletes = [rec for rec in audit.read_recent(10) if rec["action"] == "view_delete"]
    assert [(rec["result"], rec["args"]) for rec in deletes] == [("error", {"view_id": "beta"})]
    assert client.delete("/api/views/alpha", headers=AUTH_HEADERS).status_code == 200


def test_routes_are_classified() -> None:
    from novafabric.serve.authz import ROUTE_SCOPES, Scope

    assert ROUTE_SCOPES[("GET", "/api/views")] is Scope.read
    assert ROUTE_SCOPES[("POST", "/api/views")] is Scope.operate
    assert ROUTE_SCOPES[("DELETE", "/api/views/{view_id}")] is Scope.operate


def _view_cli(views_dir: Path, *args: str) -> str:
    from typer.testing import CliRunner

    from novafabric.cli.view import view_app

    result = CliRunner().invoke(view_app, [*args, "--views-dir", str(views_dir)])
    assert result.exit_code == 0, result.output
    return result.output


def _listed_by_cli(views_dir: Path) -> list[str]:
    return [v["view_id"] for v in json.loads(_view_cli(views_dir, "list", "--json"))]


def _listed_by_bar(client: TestClient) -> list[str]:
    body = client.get("/api/views", headers=AUTH_HEADERS).json()
    return [v["view_id"] for v in body["views"]]


def test_a_view_saved_in_the_bar_is_listed_and_removed_by_the_cli(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="from the bar", f="status:error")
    assert _listed_by_cli(views_dir) == ["from-the-bar"]
    _view_cli(views_dir, "rm", "from-the-bar")
    assert _listed_by_bar(client) == []


def test_a_view_saved_by_the_cli_is_listed_and_removed_in_the_bar(
    client: TestClient, views_dir: Path
) -> None:
    _view_cli(views_dir, "save", "from the cli", "--select", "count()", "--where", "status = error")
    assert _listed_by_bar(client) == ["from-the-cli"]
    r = client.delete("/api/views/from-the-cli", headers=AUTH_HEADERS)
    assert r.status_code == 200, r.text
    assert _listed_by_cli(views_dir) == []
