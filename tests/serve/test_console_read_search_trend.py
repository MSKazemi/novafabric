"""The console reads of search, trend, one session, one view and the MCP server card.

Each of these commands follows something a store holds: a recorded location, a saved
view's file, a capsule directory. These are the ways one could be made to reach outside
the server's stores, and what is said when it is refused.
"""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import console_read, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.console_read import OPERATIONS  # noqa: E402
from novafabric.serve.reader_text import clean_record, clean_text  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
SESSION = "01HZZZZZZZZZZZZZZZZZZZZZS1"
#: Never in an answer: it is only in files outside the server's stores.
OUTSIDE_MARKER = "outside-9f27c1"
WINDOW = {"since": "2026-01-01T00:00:00Z", "until": "2026-01-04T00:00:00Z"}
TREND = {"metric": "cost", **WINDOW}

SEARCH = "/api/console/read/search"
SESSION_SHOW = "/api/console/read/session-show"
VIEW_SHOW = "/api/console/read/view-show"
VIEW_LIST = "/api/console/read/view-list"
TREND_ROUTE = "/api/console/read/trend"
CARD = "/api/console/read/mcp-card-show"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home, project = tmp_path / "home", tmp_path / "project"
    (home / "capsules").mkdir(parents=True)
    project.mkdir()
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_SESSION_DIR",
        "NOVAFABRIC_VIEWS_DIR",
        "NOVAFABRIC_SERVE_PATH_ROOTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    monkeypatch.chdir(project)
    yield home


def _client(home: Path, scope: str = "admin", **options: Any) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True, **options
    )
    token = TOKEN
    if scope != "admin":
        token = f"issued-{scope}-" + "k" * 20
        token_store.issue(f"test-{scope}", token, scope)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {token}"},
        raise_server_exceptions=False,
    )


def _capsule(directory: Path, run_id: str, text: str = "hello", **fields: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"run_id": run_id, "created_at": "2026-01-02T10:00:00Z", **fields}
    (directory / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    call = {
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": text}],
        "nova.cost": {"amount": 2.0, "currency": "USD"},
    }
    (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    return directory


def _session(run_id: str, ref: str, session_id: str = SESSION) -> Path:
    directory = Path(os.environ["NOVAFABRIC_HOME"]) / "sessions" / session_id
    directory.mkdir(parents=True)
    (directory / "session.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1.0",
                "session_id": session_id,
                "session_kind": "conversation",
                "created_at": "2026-01-01T00:00:00Z",
                "member_runs": [
                    {
                        "run_id": run_id,
                        "capsule_ref": ref,
                        "sequence": 0,
                        "started_at": "2026-01-01T00:00:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return directory


def _digest(directory: Path) -> str:
    from novafabric.session.manifest import capsule_manifest_digest

    return capsule_manifest_digest(directory)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _clean(text: str, tmp_path: Path) -> None:
    for never in (str(tmp_path), tmp_path.name, "Traceback", OUTSIDE_MARKER):
        assert never not in text


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def _index(home: Path) -> None:
    from novafabric.query.content_index import reindex
    from novafabric.registry.store import get_connection

    conn = get_connection()
    try:
        reindex(conn, home / "capsules")
    finally:
        conn.close()


@pytest.mark.parametrize(
    "extra",
    [
        {"reindex": True},
        {"reindex_flag": True},
        {"all": True},
        {"capsule_dir": "x"},
        {"db_path": "x"},
        {"limit": 0},
        {"limit": 201},
        {"stream": "stdout"},
        {"text": "   "},
    ],
)
def test_search_refuses_what_writes_or_is_no_parameter(home: Path, extra: dict[str, Any]) -> None:
    response = _client(home).post(SEARCH, json={"text": "zebra", **extra})

    assert response.status_code == 422, response.text


def test_search_needs_a_text(home: Path) -> None:
    assert _client(home).post(SEARCH, json={}).status_code == 422


def test_a_registry_without_a_content_index_reads_as_empty_and_gets_none(
    home: Path, tmp_path: Path
) -> None:
    from novafabric.registry.store import get_connection, init_schema

    conn = get_connection()
    init_schema(conn)
    conn.close()
    _capsule(home / "capsules" / RUN, RUN, "count the zebra herd")
    before = _tree(tmp_path)

    response = _client(home).post(SEARCH, json={"text": "zebra"})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["items"] == []
    assert _tree(tmp_path) == before


def test_search_stops_its_query_at_the_deadline_of_the_read(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.query import content_index

    _capsule(home / "capsules" / RUN, RUN, "count the zebra herd")
    _index(home)
    monkeypatch.setattr(content_index, "_CHECK_EVERY", 1)
    stores = replace(
        console_read.ReadStores.of_this_server(), deadline=time.monotonic() - 1
    )

    with pytest.raises(TimeoutError):
        console_read._search(stores, console_read.SearchParams(text="zebra"), 100)


def test_search_keeps_to_one_stream(home: Path) -> None:
    _capsule(home / "capsules" / RUN, RUN, "count the zebra herd")
    _index(home)
    client = _client(home)

    found = client.post(SEARCH, json={"text": "zebra", "stream": "model-call-messages"})
    none = client.post(SEARCH, json={"text": "zebra", "stream": "trace"})

    assert [item["run_id"] for item in found.json()["result"]["items"]] == [RUN]
    assert none.json()["result"]["items"] == []


# ---------------------------------------------------------------------------
# session show
# ---------------------------------------------------------------------------


def _members(response: Any) -> list[dict[str, Any]]:
    assert response.status_code == 200, response.text
    return response.json()["result"]["members"]


def test_a_member_in_the_capsule_directory_is_read(home: Path) -> None:
    run = _capsule(home / "capsules" / RUN, RUN)
    _session(RUN, _digest(run))

    (member,) = _members(_client(home).post(SESSION_SHOW, json={"session_id": SESSION}))

    assert member["status"] == "ok"
    assert member["cost_by_currency"] == {"USD": 2.0}
    assert "from_session_folder" not in member  # the run view opens this one


def test_a_member_in_the_sessions_own_capsules_is_read(home: Path) -> None:
    directory = _session(RUN, "sha256:" + "0" * 64)
    bundled = _capsule(directory / "capsules" / RUN, RUN)
    manifest = directory / "session.json"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("sha256:" + "0" * 64, _digest(bundled)),
        encoding="utf-8",
    )

    (member,) = _members(_client(home).post(SESSION_SHOW, json={"session_id": SESSION}))

    assert member["status"] == "ok"
    assert member["from_session_folder"] is True


@pytest.mark.parametrize("scope", ["admin", "read"])
def test_a_copy_in_the_sessions_folder_is_told_apart_from_the_run_of_the_same_id(
    home: Path, scope: str
) -> None:
    # The store holds another capsule under this id, and the run view opens that one.
    _capsule(home / "capsules" / RUN, RUN, status="success")
    directory = _session(RUN, "sha256:" + "0" * 64)
    bundled = _capsule(directory / "capsules" / RUN, RUN, status="failure")
    manifest = directory / "session.json"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("sha256:" + "0" * 64, _digest(bundled)),
        encoding="utf-8",
    )

    (member,) = _members(
        _client(home, scope).post(SESSION_SHOW, json={"session_id": SESSION})
    )

    assert (member["status"], member["run_status"]) == ("ok", "failure")
    assert member["from_session_folder"] is True


@pytest.mark.parametrize("form", ["relative", "absolute"])
def test_another_copy_of_the_run_id_is_not_read_as_the_recorded_one_changed(
    home: Path, tmp_path: Path, form: str
) -> None:
    # The session records a capsule outside the stores, and `nova session show` reads it there.
    recorded = _capsule(tmp_path / "outside", RUN, "as recorded")
    _capsule(home / "capsules" / RUN, RUN, "another run", status="failure")
    session_dir = Path(os.environ["NOVAFABRIC_HOME"]) / "sessions" / SESSION
    location = str(recorded) if form == "absolute" else os.path.relpath(recorded, session_dir)
    _session(RUN, f"{location}@{_digest(recorded)}")

    response = _client(home).post(SESSION_SHOW, json={"session_id": SESSION})

    (member,) = _members(response)
    assert member["status"] == "missing"
    assert "capsule_dir" not in member and "run_status" not in member
    assert response.json()["result"]["stats"]["tampered"] == 0
    assert any("recorded capsule location" in w for w in response.json()["warnings"])


@pytest.mark.parametrize("form", ["relative", "absolute"])
def test_the_recorded_copy_in_the_capsule_directory_that_changed_is_still_said_as_changed(
    home: Path, form: str
) -> None:
    run = _capsule(home / "capsules" / RUN, RUN)
    session_dir = Path(os.environ["NOVAFABRIC_HOME"]) / "sessions" / SESSION
    # `nova session add` records the location relative to the session, from resolved paths.
    location = (
        str(run.resolve())
        if form == "absolute"
        else os.path.relpath(run.resolve(), session_dir.resolve())
    )
    _session(RUN, f"{location}@{_digest(run)}")
    _capsule(run, RUN, status="failure")  # changed since it was added

    (member,) = _members(_client(home).post(SESSION_SHOW, json={"session_id": SESSION}))

    assert member["status"] == "tampered"


@pytest.mark.parametrize("how", ["absolute", "relative", "run_id", "linked_run", "linked_file"])
def test_a_member_outside_the_stores_is_never_read(home: Path, tmp_path: Path, how: str) -> None:
    outside = _capsule(tmp_path / "outside", RUN, OUTSIDE_MARKER, status=OUTSIDE_MARKER)
    digest = _digest(outside)
    run_id, ref = RUN, digest
    if how == "absolute":
        ref = f"{outside}@{digest}"
    elif how == "relative":
        ref = f"../../../../outside@{digest}"
    elif how == "run_id":
        run_id = "../../outside"
    elif how == "linked_run":
        (home / "capsules" / RUN).symlink_to(outside, target_is_directory=True)
    else:
        (home / "capsules" / RUN).mkdir()
        (home / "capsules" / RUN / "capsule.yaml").symlink_to(outside / "capsule.yaml")
    _session(run_id, ref)

    response = _client(home, "read").post(SESSION_SHOW, json={"session_id": SESSION})

    (member,) = _members(response)
    assert member["status"] == "missing"
    assert "capsule_dir" not in member
    assert response.json()["warnings"]
    _clean(response.text.replace(run_id, ""), tmp_path)


@pytest.mark.parametrize("what", ["directory", "manifest"])
def test_a_linked_session_is_not_read(home: Path, tmp_path: Path, what: str) -> None:
    directory = _session(RUN, "sha256:" + "0" * 64)
    outside = tmp_path / "elsewhere"
    if what == "directory":
        directory.rename(outside)
        directory.symlink_to(outside, target_is_directory=True)
    else:
        (directory / "session.json").rename(outside)
        (directory / "session.json").symlink_to(outside)

    response = _client(home).post(SESSION_SHOW, json={"session_id": SESSION})

    assert response.status_code == 404, response.text
    _clean(response.text, tmp_path)


@pytest.mark.parametrize(
    ("session_id", "status"),
    [("01HZZZZZZZZZZZZZZZZZZZZZZZ", 404), ("../x", 422), ("abc", 422), ("a/b", 422)],
)
def test_a_session_that_is_not_there(
    home: Path, tmp_path: Path, session_id: str, status: int
) -> None:
    response = _client(home).post(SESSION_SHOW, json={"session_id": session_id})

    assert response.status_code == status, response.text
    assert str(tmp_path) not in response.text


def test_a_damaged_session_is_refused_without_its_path(home: Path, tmp_path: Path) -> None:
    (_session(RUN, "sha256:" + "0" * 64) / "session.json").write_text("{", encoding="utf-8")

    response = _client(home).post(SESSION_SHOW, json={"session_id": SESSION})

    assert response.status_code == 422, response.text
    _clean(response.text, tmp_path)


def test_below_admin_a_member_has_no_whole_path(home: Path, tmp_path: Path) -> None:
    run = _capsule(home / "capsules" / RUN, RUN)
    _session(RUN, f"{run}@{_digest(run)}")

    response = _client(home, "read").post(SESSION_SHOW, json={"session_id": SESSION})

    assert _members(response)[0]["status"] == "ok"
    _clean(response.text, tmp_path)


# ---------------------------------------------------------------------------
# view show
# ---------------------------------------------------------------------------


def _view(path: Path, view_id: str, name: str, description: str = "d") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "view_id": view_id,
                "name": name,
                "description": description,
                "query": {"select": ["count()"]},
                "created_at": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_view_is_found_by_its_name_too(home: Path) -> None:
    _view(Path(".novafabric/views/one.yaml"), "one", "Failed runs")

    response = _client(home).post(VIEW_SHOW, json={"name": "Failed runs"})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["view"]["view_id"] == "one"


@pytest.mark.parametrize("name", ["linked", "Elsewhere"])
def test_a_linked_view_file_is_not_read(home: Path, tmp_path: Path, name: str) -> None:
    outside = _view(tmp_path / "outside.yaml", "linked", "Elsewhere", OUTSIDE_MARKER)
    Path(".novafabric/views").mkdir(parents=True)
    Path(".novafabric/views/linked.yaml").symlink_to(outside)

    response = _client(home).post(VIEW_SHOW, json={"name": name})

    assert response.status_code == 404, response.text
    _clean(response.text, tmp_path)


def test_a_broken_view_is_refused_without_its_path(home: Path, tmp_path: Path) -> None:
    Path(".novafabric/views").mkdir(parents=True)
    Path(".novafabric/views/broken.yaml").write_text("{", encoding="utf-8")

    response = _client(home).post(VIEW_SHOW, json={"name": "broken"})

    assert response.status_code == 422, response.text
    _clean(response.text, tmp_path)


def test_below_admin_a_view_has_no_whole_path(home: Path, tmp_path: Path) -> None:
    _view(Path(".novafabric/views/one.yaml"), "one", "One")

    response = _client(home, "read").post(VIEW_SHOW, json={"name": "one"})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["path"].endswith("one.yaml")
    assert str(tmp_path) not in response.text


# ---------------------------------------------------------------------------
# trend
# ---------------------------------------------------------------------------


def _total(response: Any) -> float:
    assert response.status_code == 200, response.text
    return sum(b["value"] or 0 for b in response.json()["result"]["series"])


@pytest.mark.parametrize("how", ["directory", "manifest", "calls"])
def test_a_trend_never_reads_outside_the_capsule_directory(
    home: Path, tmp_path: Path, how: str
) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    outside = _capsule(tmp_path / "outside", OUTSIDE_MARKER, OUTSIDE_MARKER)
    linked = home / "capsules" / "linked"
    if how == "directory":
        linked.symlink_to(outside, target_is_directory=True)
    else:
        _capsule(linked, "linked")
        name = "capsule.yaml" if how == "manifest" else "model-calls.jsonl"
        (linked / name).unlink()
        (linked / name).symlink_to(outside / name)

    response = _client(home).post(TREND_ROUTE, json=TREND)

    assert _total(response) == 2.0
    _clean(response.text, tmp_path)


def test_a_warning_of_a_trend_names_no_path(home: Path, tmp_path: Path) -> None:
    (home / "capsules" / "broken").mkdir()
    (home / "capsules" / "broken" / "capsule.yaml").write_text("{", encoding="utf-8")

    response = _client(home).post(TREND_ROUTE, json=TREND)

    assert response.status_code == 200, response.text
    assert "skipped unreadable capsule 'broken'" in response.json()["result"]["warnings"]
    _clean(response.text, tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"metric": "tokens"},
        {"metric": "score:"},
        {"group_by": "month"},
        {"stat": "p95"},
        {"metric": "latency", "stat": "p10"},
        {"since": "soon"},
        {"since": "2026-02-01T00:00:00Z"},
        {"since": "3000d"},
        {"capsule_dir": "x"},
        {"json_file": "x"},
        {"html_file": "x"},
        {"views_dir": "x"},
    ],
)
def test_a_trend_refuses_a_bad_request(home: Path, changes: dict[str, Any]) -> None:
    body = {**TREND, **changes}
    if changes == {"since": "3000d"}:
        del body["until"]
        body["group_by"] = "day"

    response = _client(home).post(TREND_ROUTE, json=body)

    if changes == {"since": "3000d"}:
        assert response.status_code in (200, 422), response.text
    else:
        assert response.status_code == 422, response.text


def test_a_trend_of_a_saved_view(home: Path) -> None:
    _capsule(home / "capsules" / RUN, RUN, status="success")
    _view(Path(".novafabric/views/all.yaml"), "all", "All")

    response = _client(home).post(TREND_ROUTE, json={**TREND, "view": "all"})

    assert _total(response) == 2.0
    assert response.json()["result"]["view"] == "all"


@pytest.mark.parametrize("linked", [False, True])
def test_a_trend_of_a_view_that_is_not_there(home: Path, tmp_path: Path, linked: bool) -> None:
    Path(".novafabric/views").mkdir(parents=True)
    if linked:
        outside = _view(tmp_path / "outside.yaml", "other", "Other")
        Path(".novafabric/views/other.yaml").symlink_to(outside)

    response = _client(home).post(TREND_ROUTE, json={**TREND, "view": "other"})

    assert response.status_code == 404, response.text
    _clean(response.text, tmp_path)


# ---------------------------------------------------------------------------
# mcp card show
# ---------------------------------------------------------------------------


def _server_config(home: Path, text: str) -> None:
    from novafabric.server.config import default_config_path

    path = default_config_path()
    assert path.is_relative_to(home.parent), "the test must not touch a real config"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_the_card_tells_the_auth_of_this_servers_configuration(home: Path) -> None:
    _server_config(
        home,
        "oidc:\n  issuer_url: https://id.example.com\n  audience: nova\n"
        f"admin_note: {OUTSIDE_MARKER}\n",
    )

    response = _client(home, "read").post(CARD, json={})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["auth"] == {
        "type": "oidc",
        "issuer": "https://id.example.com",
    }
    assert response.json()["result"]["endpoints"] == []
    assert OUTSIDE_MARKER not in response.text


@pytest.mark.parametrize(
    "url", ["nova.example.com", "file:///etc/passwd", "ftp://x", "https://", "https://a b", ""]
)
def test_the_card_takes_only_a_web_address(home: Path, url: str) -> None:
    assert _client(home).post(CARD, json={"base_url": url}).status_code == 422


# ---------------------------------------------------------------------------
# A window at the end of the calendar
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("group_by", "until"), [("week", "9999-12-31"), ("day", "9999-12-31T12:00:00Z")]
)
def test_a_window_past_the_last_bucket_is_refused(home: Path, group_by: str, until: str) -> None:
    body = {"metric": "cost", "group_by": group_by, "since": "9999-12-30", "until": until}

    response = _client(home).post(TREND_ROUTE, json=body)

    assert response.status_code == 422, response.text


def test_trend_declares_every_store_it_reads() -> None:
    # A sealed capsule's scores are read from the score store.
    assert "score_store" in OPERATIONS["trend"].stores


# ---------------------------------------------------------------------------
# Free text of a record, below admin
# ---------------------------------------------------------------------------

#: Built from pieces so that no scanner takes this file for a leak.
MARKED_VALUE = "hunter2" + "-9f27c1aa"
PRIVATE = (
    "alice@example.com",
    "bob@corp.example",
    "carol@example.com",
    MARKED_VALUE,
    "plain-" + "value-77",
    "/srv/team/secret-plan",
)


def _private_session() -> None:
    directory = _session(RUN, "sha256:" + "a" * 64)
    path = directory / "session.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["user_ref"] = "alice@example.com"
    record["metadata"] = {
        "contact": "bob@corp.example",
        "api_key": "plain-" + "value-77",
        "note": f"password={MARKED_VALUE}",
        "plan": "/srv/team/secret-plan/q3.txt",
        "topic": "triage",
    }
    record["member_runs"][0]["role"] = "reviewer carol@example.com /srv/team/secret-plan/r.md"
    path.write_text(json.dumps(record), encoding="utf-8")


def _private_view() -> None:
    path = Path.cwd() / ".novafabric" / "views" / "mine.json"
    _view(path, "mine", "mine", "ask bob@corp.example, see /srv/team/secret-plan/p.md")
    document = json.loads(path.read_text(encoding="utf-8"))
    document["created_by"] = "carol@example.com"
    document["tags"] = [f"password={MARKED_VALUE}"]
    path.write_text(json.dumps(document), encoding="utf-8")


PRIVATE_READS = [
    (_private_session, SESSION_SHOW, {"session_id": SESSION}),
    (_private_session, "/api/console/read/session-list", {}),
    (_private_view, VIEW_SHOW, {"name": "mine"}),
    (_private_view, "/api/console/read/view-list", {}),
]


@pytest.mark.parametrize(("write", "route", "body"), PRIVATE_READS)
def test_below_admin_the_free_text_of_a_record_is_cleaned(
    home: Path, write: Any, route: str, body: dict[str, Any]
) -> None:
    write()

    response = _client(home, "read").post(route, json=body)

    assert response.status_code == 200, response.text
    for never in PRIVATE:
        assert never not in response.text
    assert any("withheld" in warning for warning in response.json()["warnings"])


@pytest.mark.parametrize(("write", "route", "body"), PRIVATE_READS)
def test_admin_keeps_the_whole_record(
    home: Path, write: Any, route: str, body: dict[str, Any]
) -> None:
    write()

    response = _client(home).post(route, json=body)

    assert response.status_code == 200, response.text
    assert "@" in response.text and "/srv/team/secret-plan" in response.text
    assert response.json()["warnings"] == []


def _view_named_by_an_address(home: Path) -> str:
    _capsule(home / "capsules" / RUN, RUN)
    path = Path.cwd() / ".novafabric" / "views" / "erin-example-com.json"
    _view(path, "erin-example-com", "erin@example.com")
    return "erin-example-com"


def test_below_admin_a_view_read_does_not_repeat_a_withheld_name(home: Path) -> None:
    stored = _view_named_by_an_address(home)
    client = _client(home, "read")

    listed = client.post(VIEW_LIST, json={})

    assert listed.status_code == 200, listed.text
    assert "erin" not in listed.text
    (item,) = listed.json()["result"]
    shown = item["view_id"]
    assert shown.startswith("view-withheld-")
    # The id that the list shows reads the view, and so does the stored one.
    for ref in (shown, stored):
        found = client.post(VIEW_SHOW, json={"name": ref})
        assert found.status_code == 200, found.text
        assert "erin" not in found.text
        assert found.json()["result"]["view"]["view_id"] == shown
        assert found.json()["result"]["path"] == "[REDACTED]"
        trend = client.post(TREND_ROUTE, json={**TREND, "view": ref})
        assert trend.status_code == 200, trend.text
        assert "erin" not in trend.text
        assert trend.json()["result"]["view"] == shown


def test_below_admin_the_view_list_is_ordered_by_the_shown_ids(home: Path) -> None:
    views = Path.cwd() / ".novafabric" / "views"
    for view_id, name in (("aaa", "aaa"), ("erin-example-com", "erin@example.com"), ("mmm", "m")):
        _view(views / f"{view_id}.json", view_id, name)

    listed = _client(home, "read").post(VIEW_LIST, json={}).json()["result"]

    ids = [item["view_id"] for item in listed]
    assert ids == sorted(ids)
    assert ids[:2] == ["aaa", "mmm"] and ids[2].startswith("view-withheld-")


def test_admin_reads_a_view_under_its_stored_id(home: Path) -> None:
    stored = _view_named_by_an_address(home)
    client = _client(home)

    assert client.post(VIEW_LIST, json={}).json()["result"][0]["view_id"] == stored
    found = client.post(VIEW_SHOW, json={"name": stored}).json()["result"]
    assert found["view"]["view_id"] == stored
    assert found["path"].endswith("erin-example-com.json")
    trend = client.post(TREND_ROUTE, json={**TREND, "view": stored})
    assert trend.json()["result"]["view"] == stored


def test_cleaning_keeps_what_identifies_a_session(home: Path) -> None:
    _private_session()

    found = _client(home, "read").post(SESSION_SHOW, json={"session_id": SESSION}).json()["result"]

    assert found["session"]["session_id"] == SESSION
    assert found["session"]["member_runs"][0]["run_id"] == RUN
    assert found["session"]["member_runs"][0]["capsule_ref"] == "sha256:" + "a" * 64
    assert found["session"]["created_at"] == "2026-01-01T00:00:00Z"
    assert found["session"]["metadata"]["topic"] == "triage"
    assert found["members"][0]["status"] == "missing"
    assert found["stats"]["turns"] == 1


# ---------------------------------------------------------------------------
# A lookup by name stops: at a count of files, and at the deadline
# ---------------------------------------------------------------------------


def test_a_lookup_by_name_reads_at_most_so_many_files(tmp_path: Path) -> None:
    from novafabric.views.errors import ViewScanLimitError
    from novafabric.views.store import resolve_view_file

    for i in range(4):
        _view(tmp_path / f"v{i}.json", f"v{i}", f"name {i}")
    read: list[int] = []

    with pytest.raises(ViewScanLimitError):
        resolve_view_file("name 3", tmp_path, most=2, on_file=lambda: read.append(1))

    assert len(read) == 2
    assert resolve_view_file("v3", tmp_path, most=2).name == "v3.json"
    assert resolve_view_file("name 1", tmp_path, most=2).name == "v1.json"


def test_a_name_past_the_cap_is_said(home: Path) -> None:
    most = OPERATIONS["view.show"].max_rows
    views = Path.cwd() / ".novafabric" / "views"
    for i in range(most + 1):
        _view(views / f"v{i:04}.json", f"v{i:04}", f"name {i}")

    response = _client(home).post(VIEW_SHOW, json={"name": f"name {most}"})

    assert response.status_code == 404, response.text
    assert f"first {most}" in response.json()["detail"]


@pytest.mark.parametrize(
    ("route", "body"),
    [(VIEW_SHOW, {"name": "the name"}), (TREND_ROUTE, {**TREND, "view": "the name"})],
)
def test_a_lookup_by_name_stops_at_the_deadline(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, Any]
) -> None:
    _view(Path.cwd() / ".novafabric" / "views" / "mine.json", "mine", "the name")

    def over(stores: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(console_read, "_check_time", over)

    response = _client(home).post(route, json=body)

    assert response.status_code == 504, response.text


# ---------------------------------------------------------------------------
# The manifest limits of a request
# ---------------------------------------------------------------------------


def test_a_session_member_over_the_manifest_limit_is_413(home: Path) -> None:
    run = _capsule(home / "capsules" / RUN, RUN, note="x" * 500)
    _session(RUN, _digest(run))
    size = (run / "capsule.yaml").stat().st_size

    over = _client(home, "read", max_diff_manifest_bytes=size - 1)
    response = over.post(SESSION_SHOW, json={"session_id": SESSION})

    assert response.status_code == 413, response.text
    at = _client(home, "read", max_diff_manifest_bytes=size)
    assert at.post(SESSION_SHOW, json={"session_id": SESSION}).status_code == 200


@pytest.mark.parametrize("name", ["capsule.yaml", ".seal/manifest.dsse"])
def test_a_trend_leaves_out_a_manifest_over_the_limit(home: Path, name: str) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    big = _capsule(home / "capsules" / "big", "01HZZZZZZZZZZZZZZZZZZZZZZB")
    target = big / name
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps({"run_id": "x" * 5000}), encoding="utf-8")
    client = _client(home, "read", max_diff_manifest_bytes=2000)

    response = client.post(TREND_ROUTE, json=TREND)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert sum(bucket["value"] or 0 for bucket in result["series"]) == 2.0
    assert "skipped capsule 'big': its manifest is over this server's read limit" in (
        result["warnings"]
    )


def test_a_trend_holds_the_signed_manifest_to_the_limits(home: Path) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    big = _capsule(home / "capsules" / "big", "01HZZZZZZZZZZZZZZZZZZZZZZB")
    signed = {"run_id": "01HZZZZZZZZZZZZZZZZZZZZZZB", "note": [0] * 500}
    (big / ".seal").mkdir()
    (big / ".seal" / "manifest.dsse").write_text(
        json.dumps(
            {
                "payloadType": "application/vnd.novafabric.capsule+json",
                "payload": base64.b64encode(json.dumps(signed).encode()).decode(),
                "signatures": [],
            }
        ),
        encoding="utf-8",
    )
    client = _client(home, "read", max_diff_values=200)

    response = client.post(TREND_ROUTE, json=TREND)

    assert response.status_code == 200, response.text
    assert "skipped capsule 'big': its manifest is over this server's read limit" in (
        response.json()["result"]["warnings"]
    )


# ---------------------------------------------------------------------------
# Envelopes that cannot be used do not fail a trend
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "envelope", ["not json", "[]", '{"payload": 1}', '{"payload": null}', '{"payload": "%%%"}', "{}"]
)
def test_a_trend_skips_a_capsule_with_an_unusable_envelope(home: Path, envelope: str) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    bad = _capsule(home / "capsules" / "bad", "01HZZZZZZZZZZZZZZZZZZZZZZB")
    (bad / ".seal").mkdir()
    (bad / ".seal" / "manifest.dsse").write_text(envelope, encoding="utf-8")
    client = _client(home, "read", max_diff_values=200)

    response = client.post(TREND_ROUTE, json=TREND)

    assert response.status_code == 200, response.text
    assert sum(b["value"] or 0 for b in response.json()["result"]["series"]) == 2.0


# ---------------------------------------------------------------------------
# What is cleaned is decided by the position in the record, not by a key's name
# ---------------------------------------------------------------------------

#: A key and an address as a user could type them into a view or a session.
KEY = "sk-" + "proj-" + "Ab3dEf6hIj9k" * 4


@pytest.mark.parametrize(
    ("route", "body"),
    [(SESSION_SHOW, {"session_id": SESSION}), ("/api/console/read/session-list", {})],
)
def test_metadata_keys_named_like_record_fields_are_cleaned(
    home: Path, route: str, body: dict[str, Any]
) -> None:
    directory = _session(RUN, "sha256:" + "a" * 64)
    path = directory / "session.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["metadata"] = {
        "path": "erin@example.com in /srv/team/secret-plan/a",
        "capsule_dir": "frank@example.com",
        "capsule_ref": "grace@example.com",
    }
    path.write_text(json.dumps(record), encoding="utf-8")

    response = _client(home, "read").post(route, json=body)

    assert response.status_code == 200, response.text
    for never in ("erin@", "frank@", "grace@", "/srv/team/secret-plan"):
        assert never not in response.text


def test_an_address_in_the_name_of_a_recorded_location_is_masked(home: Path) -> None:
    _session(RUN, "runs/erin@example.com@sha256:" + "a" * 64)

    response = _client(home, "read").post(SESSION_SHOW, json={"session_id": SESSION})

    assert response.status_code == 200, response.text
    assert "erin@" not in response.text
    assert "sha256:" + "a" * 64 in response.text


@pytest.mark.parametrize("scope", ["read", "admin"])
def test_a_trend_of_a_view_cleans_the_filter_below_admin(home: Path, scope: str) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    path = Path.cwd() / ".novafabric" / "views" / "mine.json"
    _view(path, "mine", "mine")
    document = json.loads(path.read_text(encoding="utf-8"))
    document["query"] = {
        "select": ["count()"],
        "where": ['asset = "erin@example.com"', f'tag = "{KEY}"'],
    }
    path.write_text(json.dumps(document), encoding="utf-8")

    response = _client(home, scope).post(TREND_ROUTE, json={**TREND, "view": "mine"})

    assert response.status_code == 200, response.text
    shown = "erin@example.com" in response.text and KEY in response.text
    assert shown is (scope == "admin")
    if scope == "read":
        assert "erin@" not in response.text and KEY not in response.text
        assert response.json()["result"]["filters"]["where"][0].startswith("asset = ")


def test_cleaning_a_view_keeps_its_query(home: Path) -> None:
    path = Path.cwd() / ".novafabric" / "views" / "mine.json"
    _view(path, "mine", "mine")
    document = json.loads(path.read_text(encoding="utf-8"))
    query = {"select": ["sum(total_tokens)", "count()"], "group_by": ["total_tokens", "model"]}
    document["query"] = query
    path.write_text(json.dumps(document), encoding="utf-8")

    response = _client(home, "read").post(VIEW_SHOW, json={"name": "mine"})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["view"]["query"] == query


def test_two_keys_that_clean_to_one_are_both_kept() -> None:
    found = clean_record({"metadata": {"a@example.com": "first", "b@example.com": "second"}})

    assert sorted(found["metadata"].values()) == ["first", "second"]
    assert not any("@" in key for key in found["metadata"])


def test_cleaning_stops_at_the_deadline(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _private_session()

    def over(stores: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(console_read, "_check_time", over)

    # The list itself asks for no time check: only the cleaning of its text does.
    response = _client(home, "read").post("/api/console/read/session-list", json={})

    assert response.status_code == 504, response.text


@pytest.mark.parametrize(
    "address",
    [
        "jöran@bücher.example",
        "иван@пример.рф",
        "info@xn--e1afmkfd.xn--p1ai",
        "alice%40example.com",
        "root@10.11.12.13",
        "root@[10.11.12.13]",
        "a" * 80 + "@example.com",
        "o'brien@example.com",
    ],
)
def test_the_shapes_of_an_address_are_masked(address: str) -> None:
    found = clean_text(f"ask '{address}' today")

    assert "[MASKED:email]" in found and found.endswith("today")
    assert address.split("@")[0].split("%40")[0][-4:] not in found


@pytest.mark.parametrize(
    "location",
    [
        r"C:\Users\erin\secret-plan.txt",
        r"C:\Program Files\Secret Dir\secret-plan.txt",
        r"C:\\Users\\erin\\secret-plan.txt",
        r"\\fileserver\team\secret-plan.txt",
        "-I/srv/erin/secret-plan.txt",
        "--include/srv/erin/secret-plan.txt",
        "/srv/erin/My Files/secret-plan.txt",
    ],
)
def test_the_shapes_of_a_server_path_are_shortened(location: str) -> None:
    found = clean_text(f"see {location}" if not location.startswith("/") else location)

    assert "secret-plan.txt" in found
    for never in ("erin", "Users", "Program", "fileserver", "My Files", "/srv"):
        assert never not in found


@pytest.mark.parametrize(
    "text",
    [
        "sum(total_tokens)",
        "python@3.11 and node@20",
        "read/write and/or both",
        "the triage of 2026-01-02",
    ],
)
def test_ordinary_text_is_left_as_it_is(text: str) -> None:
    assert clean_text(text) == text


@pytest.mark.parametrize(
    "text",
    ["/help shows the usage and/or the docs", "/run nightly, then open the report"],
)
def test_prose_that_starts_with_a_slash_is_not_cut(text: str) -> None:
    assert clean_text(text).endswith(text.split(" ", 1)[1])


def test_below_admin_a_view_has_no_hash_of_what_is_withheld(home: Path) -> None:
    views = Path(".novafabric/views")
    _view(views / "plain.yaml", "plain", "Plain")
    _view(views / "private.yaml", "private", "Private", "ask erin@example.com")
    reader, admin = _client(home, "read"), _client(home)

    def shown(client: TestClient, name: str) -> str:
        response = client.post(VIEW_SHOW, json={"name": name})
        assert response.status_code == 200, response.text
        return str(response.json()["result"]["view_hash"])

    def listed(client: TestClient) -> dict[str, str]:
        response = client.post(VIEW_LIST, json={})
        assert response.status_code == 200, response.text
        return {v["view_id"]: v["view_hash"] for v in response.json()["result"]}

    whole = listed(admin)
    assert whole["private"].startswith("sha256:") and shown(admin, "private") == whole["private"]
    assert listed(reader) == {"plain": whole["plain"], "private": "[REDACTED]"}
    assert shown(reader, "private") == "[REDACTED]"
    assert shown(reader, "plain") == whole["plain"]


def test_cleaning_takes_any_key_and_withholds_what_is_no_json() -> None:
    record = {
        "metadata": {
            1: "a",
            b"token": "abc",
            "blob": b"password=abc",
            "set": {"erin@example.com"},
            "pair": ("erin@example.com", 2),
            "other": object(),
        }
    }

    shown = clean_record(record)["metadata"]

    assert shown["1"] == "a" and shown["token"] == "[REDACTED]"
    assert shown["blob"] == "[REDACTED]" and shown["other"] == "[REDACTED]"
    assert shown["set"] == ["[MASKED:email]"]
    assert shown["pair"] == ["[MASKED:email]", 2]


# ---------------------------------------------------------------------------
# The size of the files of a run and of a session
# ---------------------------------------------------------------------------


def _limit(monkeypatch: pytest.MonkeyPatch, most: int) -> None:
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", most)


@pytest.mark.parametrize("name", ["model-calls.jsonl", "scores.jsonl"])
def test_a_trend_leaves_out_a_run_with_a_log_over_the_limit(
    home: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _capsule(home / "capsules" / RUN, RUN)
    big = _capsule(home / "capsules" / "big", "01HZZZZZZZZZZZZZZZZZZZZZZB")
    (big / name).write_text((big / "model-calls.jsonl").read_text() * 40, encoding="utf-8")
    _limit(monkeypatch, (big / name).stat().st_size - 1)

    response = _client(home, "read").post(TREND_ROUTE, json=TREND)

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert sum(bucket["value"] or 0 for bucket in result["series"]) == 2.0
    assert f"skipped capsule 'big': its {name} is over this server's read limit" in (
        result["warnings"]
    )


def test_a_session_member_with_a_log_over_the_limit_is_413(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _capsule(home / "capsules" / RUN, RUN, text="x" * 2000)
    _session(RUN, _digest(run))
    size = (run / "model-calls.jsonl").stat().st_size
    _limit(monkeypatch, size - 1)
    client = _client(home, "read")

    response = client.post(SESSION_SHOW, json={"session_id": SESSION})

    assert response.status_code == 413, response.text
    assert "model-calls.jsonl" in response.json()["detail"]
    assert "`nova session show` prints it" in response.json()["detail"]
    _limit(monkeypatch, size)
    assert client.post(SESSION_SHOW, json={"session_id": SESSION}).status_code == 200


def test_a_session_manifest_over_the_limit_is_413_and_left_out_of_the_list(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _session(RUN, "sha256:" + "a" * 64)
    size = (directory / "session.json").stat().st_size
    _limit(monkeypatch, size - 1)
    client = _client(home, "read")

    shown = client.post(SESSION_SHOW, json={"session_id": SESSION})
    listed = client.post("/api/console/read/session-list", json={})

    assert shown.status_code == 413, shown.text
    assert listed.status_code == 200, listed.text
    assert listed.json()["result"] == []
    assert any("1 session" in warning for warning in listed.json()["warnings"])
    _limit(monkeypatch, size)
    assert client.post(SESSION_SHOW, json={"session_id": SESSION}).status_code == 200


def test_the_command_reads_files_over_the_console_limit(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    run = _capsule(home / "capsules" / RUN, RUN)
    _session(RUN, f"../../../capsules/{RUN}@{_digest(run)}")
    _limit(monkeypatch, 1)

    result = CliRunner().invoke(app, ["session", "show", SESSION, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["members"][0]["cost_by_currency"] == {"USD": 2.0}
