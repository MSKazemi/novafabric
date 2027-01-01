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


def test_a_view_filtered_on_partial_runs_is_saved_and_listed(client: TestClient) -> None:
    r = _save(client, name="cut off", status="partial")
    assert r.status_code == 200, r.text  # type: ignore[attr-defined]
    (view,) = client.get("/api/views", headers=AUTH_HEADERS).json()["views"]
    # A listed view carries its status as a term of the bar, not as the chip.
    assert view["dashboard"]["f"] == "status:partial"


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


def test_the_routes_refuse_a_linked_project_views_directory(
    tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.views import SavedView, save_view

    elsewhere, project = tmp_path / "elsewhere", tmp_path / "project"
    view = SavedView.model_validate({
        "view_id": "theirs", "name": "theirs", "query": {"select": ["count()"]},
        "created_at": "2026-07-15T10:00:00Z",
    })
    save_view(view, elsewhere)
    (project / ".novafabric").mkdir(parents=True)
    (project / ".novafabric" / "views").symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.delenv("NOVAFABRIC_VIEWS_DIR")
    monkeypatch.chdir(project)

    assert _save(client, name="mine", f="status:error").status_code == 422  # type: ignore[attr-defined]
    deleted = client.delete("/api/views/theirs", headers=AUTH_HEADERS)

    assert deleted.status_code == 422, deleted.text
    assert "is a link" in deleted.json()["detail"]
    assert [p.name for p in elsewhere.iterdir()] == ["theirs.yaml"]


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


# ---------------------------------------------------------------------------
# Below admin the text a user typed into a view is cleaned
# ---------------------------------------------------------------------------

#: Built from pieces so that no scanner takes this file for a leak.
KEY = "sk-" + "proj-" + "Ab3dEf6hIj9k" * 4
NEVER = ("erin@example.com", KEY, "/srv/team/secret-plan")


def _private_view(views_dir: Path, view_id: str, where: list[str], **fields: object) -> None:
    views_dir.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": "0.1.0",
        "view_id": view_id,
        "name": view_id,
        "created_at": "2026-01-01T00:00:00Z",
        "query": {"select": ["count()"], "where": where},
        **fields,
    }
    (views_dir / f"{view_id}.json").write_text(json.dumps(document), encoding="utf-8")


def _reader() -> dict[str, str]:
    from novafabric.serve import token_store

    secret = "issued-read-" + "k" * 20
    token_store.issue("test-read", secret, "read")
    return {**H, "Authorization": f"Bearer {secret}"}


@pytest.mark.parametrize(
    "fields",
    [
        {"description": "ask erin@example.com"},
        {"description": f"key {KEY}"},
        {"description": "see /srv/team/secret-plan/p.md"},
        {"tags": ["erin@example.com"]},
        {"created_by": "erin@example.com"},
    ],
)
def test_below_admin_a_listed_view_is_cleaned(
    client: TestClient, views_dir: Path, fields: dict[str, object]
) -> None:
    _private_view(views_dir, "mine", ["model = gpt-4o"], **fields)

    response = client.get("/api/views", headers=_reader())

    assert response.status_code == 200, response.text
    for never in NEVER:
        assert never not in response.text
    (view,) = response.json()["views"]
    assert view["dashboard"]["f"] == "model:gpt-4o"


@pytest.mark.parametrize(
    "where",
    ['asset = "erin@example.com"', f'tag = "{KEY}"', 'asset = "/srv/team/secret-plan/a"'],
)
def test_below_admin_a_filter_with_private_text_is_not_offered(
    client: TestClient, views_dir: Path, where: str
) -> None:
    _private_view(views_dir, "mine", [where])

    response = client.get("/api/views", headers=_reader())

    for never in NEVER:
        assert never not in response.text
    (view,) = response.json()["views"]
    # A cleaned filter would select other runs than the view does.
    assert view["dashboard"] is None
    assert "withheld" in view["dashboard_unavailable_reason"]


def test_below_admin_a_reason_and_a_warning_repeat_no_private_text(
    client: TestClient, views_dir: Path
) -> None:
    _private_view(views_dir, "mine", ['asset in ("erin@example.com")'])
    _private_view(views_dir, "broken", [], created_at=["erin@example.com"])

    response = client.get("/api/views", headers=_reader())

    assert response.status_code == 200, response.text
    assert response.json()["warnings"], "the broken file is warned about"
    assert "erin@" not in response.text


def test_admin_keeps_a_listed_view_whole(client: TestClient, views_dir: Path) -> None:
    _private_view(views_dir, "mine", [f'tag = "{KEY}"'], description="ask erin@example.com")

    body = client.get("/api/views", headers=AUTH_HEADERS).json()

    (view,) = body["views"]
    assert view["description"] == "ask erin@example.com"
    assert view["query"]["where"] == [f'tag = "{KEY}"']
    assert KEY in view["dashboard"]["f"]


def test_below_admin_a_saved_view_is_answered_cleaned(
    client: TestClient, views_dir: Path
) -> None:
    from novafabric.serve import token_store

    secret = "issued-operate-" + "k" * 20
    token_store.issue("test-operate", secret, "operate")
    headers = {**H, "Authorization": f"Bearer {secret}"}

    response = client.post(
        "/api/views", json={"name": "mine", "description": "ask erin@example.com"}, headers=headers
    )

    assert response.status_code == 200, response.text
    assert "erin@" not in response.text
    assert load_view("mine", views_dir).description == "ask erin@example.com"


def _yaml_view(views_dir: Path, view_id: str, query: str, **more: str) -> None:
    views_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"view_id: {view_id}", f"name: {view_id}", "created_at: '2026-01-01T00:00:00Z'"]
    lines += [f"{key}: {value}" for key, value in more.items()]
    (views_dir / f"{view_id}.yaml").write_text("\n".join([*lines, f"query: {query}", ""]))


def _listed(c: TestClient, headers: dict[str, str]) -> dict[str, dict[str, object]]:
    answer = c.get("/api/views", headers=headers)
    assert answer.status_code == 200, answer.text
    return {v["view_id"]: v for v in answer.json()["views"]}


def test_keys_that_clean_to_one_text_are_numbered_in_linear_time(
    client: TestClient, views_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import reader_text

    keys = ", ".join(f"a{n}@x.com: {n}" for n in range(700))
    _yaml_view(views_dir, "many", f"{{select: ['count()'], x: {{{keys}}}}}")
    calls: list[str] = []
    clean = reader_text.clean_text
    monkeypatch.setattr(reader_text, "clean_text", lambda v: calls.append(v) or clean(v))

    shown = _listed(client, _reader())["many"]["query"]["x"]

    assert len(shown) == 700 and set(shown.values()) == set(range(700))
    assert len(calls) < 1000, "a colliding key is cleaned once, not once per earlier key"


def test_a_listing_that_takes_too_long_to_clean_is_answered_504(
    client: TestClient, views_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve.routers import saved_views

    _yaml_view(views_dir, "one", "{select: ['count()']}")
    monkeypatch.setattr(saved_views, "CLEANING_SECONDS", -1.0, raising=False)

    late = client.get("/api/views", headers=_reader())

    assert late.status_code == 504, late.text
    assert client.get("/api/views", headers=AUTH_HEADERS).status_code == 200


def test_yaml_values_that_are_no_json_are_cleaned_for_a_reader(
    client: TestClient, views_dir: Path
) -> None:
    import base64

    secret = "pass" + "word=" + "hunter2hunter2"
    blob = base64.b64encode(secret.encode()).decode()
    _yaml_view(
        views_dir,
        "odd",
        "{select: ['count()'], extra: {1: a, 2026-01-02: b},"
        f" blob: !!binary {blob}, who: !!set {{erin@example.com: null}},"
        " raw: !!binary //4=}",
    )

    answer = client.get("/api/views", headers=_reader())

    assert answer.status_code == 200, answer.text
    assert "hunter2" not in answer.text and "erin@example.com" not in answer.text
    assert blob not in answer.text


def test_a_view_with_bytes_that_are_no_text_does_not_break_the_listing(
    client: TestClient, views_dir: Path
) -> None:
    _yaml_view(views_dir, "good", "{select: ['count()']}")
    _yaml_view(views_dir, "raw", "{select: ['count()'], x: !!binary //4=}")

    answer = client.get("/api/views", headers=AUTH_HEADERS)

    assert answer.status_code == 200, answer.text
    assert [v["view_id"] for v in answer.json()["views"]] == ["good"]
    assert any("raw.yaml" in w for w in answer.json()["warnings"])


def test_a_reader_gets_no_reason_that_quotes_a_withheld_value(
    client: TestClient, views_dir: Path
) -> None:
    _yaml_view(views_dir, "since", "{select: ['count()'], since: {x: '/srv/my team/plan'}}")

    view = _listed(client, _reader())["since"]

    assert "my team" not in str(view)
    assert "withheld" in str(view["dashboard_unavailable_reason"])


@pytest.mark.parametrize(
    ("query", "more"),
    [
        ("{select: ['count()'], where: ['tag:erin@example.com']}", {}),
        ("{select: ['count()']}", {"description": "ask erin@example.com"}),
        ("{select: ['count()'], extra: {token: abc}}", {}),
    ],
)
def test_a_reader_gets_no_hash_of_what_is_withheld(
    client: TestClient, views_dir: Path, query: str, more: dict[str, str]
) -> None:
    _yaml_view(views_dir, "private", query, **more)
    _save(client, name="Plain", f="model:gpt-4o")

    shown = _listed(client, _reader())
    whole = _listed(client, AUTH_HEADERS)

    assert whole["private"]["view_hash"].startswith("sha256:")
    assert shown["private"]["view_hash"] == "[REDACTED]"
    assert shown["plain"]["view_hash"] == whole["plain"]["view_hash"]


# ---------------------------------------------------------------------------
# The id is made from the name, so below admin it is withheld with the name
# ---------------------------------------------------------------------------

#: A typed name, and what its id would show of it. Built from pieces, as ``KEY``.
WITHHELD_NAMES = [
    ("erin@example.com", "erin"),
    ("runs of /home/erin/secret-plan", "erin"),  # the last part of a path is kept
    ("AKIA" + "QRSTUVWXYZ234567", "qrstuvwxyz234567"),
    ("ghp_" + "Ab3dEf6hIj9k" * 3, "ab3def6hij9k"),
]


def _operator() -> dict[str, str]:
    from novafabric.serve import token_store

    secret = "issued-operate-" + "k" * 20
    token_store.issue("test-operate", secret, "operate")
    return {**H, "Authorization": f"Bearer {secret}"}


@pytest.mark.parametrize(("name", "residue"), WITHHELD_NAMES)
def test_below_admin_the_id_does_not_repeat_a_withheld_name(
    client: TestClient, views_dir: Path, name: str, residue: str
) -> None:
    assert _save(client, name=name).status_code == 200  # type: ignore[attr-defined]
    (stored,) = list_views(views_dir)[0]

    response = client.get("/api/views", headers=_reader())

    assert response.status_code == 200, response.text
    assert stored.view_id not in response.text
    assert residue not in response.text.lower()
    (view,) = response.json()["views"]
    assert view["view_id"].startswith("view-withheld-")
    assert view["cli_equivalent"] == "[REDACTED]"
    assert view["view_hash"] == "[REDACTED]"
    whole = client.get("/api/views", headers=AUTH_HEADERS).json()["views"][0]
    assert whole["view_id"] == stored.view_id
    assert whole["cli_equivalent"].endswith(stored.view_id)


@pytest.mark.parametrize(
    "query",
    [
        "{select: ['count()'], where: ['model IN (a, b)']}",  # no filter-bar form
        "{select: ['count()'], nonsense: 1}",  # no longer compiles
    ],
)
def test_below_admin_no_reason_quotes_a_withheld_id(
    client: TestClient, views_dir: Path, query: str
) -> None:
    _yaml_view(views_dir, "erin-example-com", query)
    path = views_dir / "erin-example-com.yaml"
    path.write_text(path.read_text().replace("name: erin-example-com", "name: erin@example.com"))

    response = client.get("/api/views", headers=_reader())

    assert response.status_code == 200, response.text
    assert "erin" not in response.text
    (view,) = response.json()["views"]
    assert view["dashboard"] is None
    assert view["dashboard_unavailable_reason"]


def test_below_admin_the_answer_of_a_save_does_not_repeat_the_name(
    client: TestClient, views_dir: Path
) -> None:
    response = client.post("/api/views", json={"name": "erin@example.com"}, headers=_operator())

    assert response.status_code == 200, response.text
    assert "erin" not in response.text
    assert response.json()["view"]["view_id"].startswith("view-withheld-")
    assert load_view("erin-example-com", views_dir).name == "erin@example.com"


def test_the_id_shown_in_place_of_a_withheld_one_removes_its_view(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="erin@example.com")
    _save(client, name="frank@example.com")
    headers = _operator()
    listed = client.get("/api/views", headers=headers).json()["views"]
    first, second = (v["view_id"] for v in listed)
    assert first != second

    response = client.delete(f"/api/views/{first}", headers=headers)

    assert response.status_code == 200, response.text
    assert "erin" not in response.text and "frank" not in response.text
    # Which of the two was first is up to the key; what is left is the other one.
    (remaining,) = [v.view_id for v in list_views(views_dir)[0]]
    assert remaining in {"erin-example-com", "frank-example-com"}
    left = client.get("/api/views", headers=headers).json()["views"]
    assert [v["view_id"] for v in left] == [second]
    assert client.delete(f"/api/views/{first}", headers=headers).status_code == 404


def test_the_stored_id_of_a_withheld_view_still_removes_it(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="erin@example.com")

    response = client.delete("/api/views/erin-example-com", headers=_operator())

    assert response.status_code == 200, response.text
    assert list_views(views_dir)[0] == []


def test_below_admin_an_unknown_id_lists_no_other_ids(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="erin@example.com")

    response = client.delete("/api/views/nope", headers=_operator())

    assert response.status_code == 404, response.text
    assert "erin" not in response.text
    assert "erin-example-com" in client.delete("/api/views/nope", headers=AUTH_HEADERS).text


def test_below_admin_a_name_with_nothing_to_withhold_keeps_its_id(
    client: TestClient, views_dir: Path
) -> None:
    _save(client, name="Weekly cost", f="model:gpt-4o")

    (view,) = _listed(client, _reader()).values()

    assert view["view_id"] == "weekly-cost"
    assert view["cli_equivalent"].endswith("weekly-cost")


def test_below_admin_a_view_file_that_cannot_be_read_is_counted_not_named(
    client: TestClient, views_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve.routers import saved_views

    views_dir.mkdir(parents=True)
    (views_dir / "erin-example-com.yaml").write_text("x: [", encoding="utf-8")
    _yaml_view(views_dir, "good", "{select: ['count()']}")
    _yaml_view(views_dir, "later", "{select: ['count()']}")

    for limit, rest in ((500, []), (2, ["only the first 2 of 3 view files are listed"])):
        monkeypatch.setattr(saved_views, "MAX_LISTED_ROWS", limit)
        response = client.get("/api/views", headers=_reader())

        assert response.status_code == 200, response.text
        assert "erin" not in response.text
        counted, *others = response.json()["warnings"]
        assert counted == "1 view file(s) cannot be read; `nova view list` names them"
        assert [other.split(";")[0] for other in others] == rest
        whole = client.get("/api/views", headers=AUTH_HEADERS).json()["warnings"]
        assert "erin-example-com.yaml" in whole[0]


def test_below_admin_a_view_added_during_a_listing_names_no_file(
    client: TestClient, views_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The count is taken after the listing: a file added between them makes it say
    # "more than listed" when the last warning is about a file and not about the limit.
    from novafabric import views
    from novafabric.serve.routers import saved_views

    views_dir.mkdir(parents=True)
    _yaml_view(views_dir, "good", "{select: ['count()']}")
    (views_dir / "zz-erin-example-com.yaml").write_text("x: [", encoding="utf-8")
    monkeypatch.setattr(saved_views, "MAX_LISTED_ROWS", 2)
    count = views.count_view_files

    def _count_after_one_more(base: Path, **options: bool) -> int:
        _yaml_view(views_dir, "added", "{select: ['count()']}")
        return count(base, **options)

    monkeypatch.setattr(views, "count_view_files", _count_after_one_more)

    response = client.get("/api/views", headers=_reader())

    assert response.status_code == 200, response.text
    assert "erin" not in response.text
    assert response.json()["warnings"] == [
        "1 view file(s) cannot be read; `nova view list` names them"
    ]


def test_below_admin_the_order_of_a_listing_says_nothing_about_a_withheld_id(
    client: TestClient, views_dir: Path
) -> None:
    for name in ("aaa", "erin@example.com", "mmm"):  # by stored id: aaa, erin-..., mmm
        _save(client, name=name)

    listed = client.get("/api/views", headers=_operator()).json()["views"]

    ids = [v["view_id"] for v in listed]
    assert ids == sorted(ids)
    assert ids[:2] == ["aaa", "mmm"] and ids[2].startswith("view-withheld-")
