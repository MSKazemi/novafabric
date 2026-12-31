"""`nova server workspace|service-account|webhook` read a server over HTTP, and only read.

Each command is one GET on an existing route, so the server decides who may read.
The tests drive the real server app through a TestClient standing in for
``httpx.get`` and pin what is printed, the exit codes (0 read, 1 refused or
unusable answer, 2 usage error), the role refusals and what a workspace-bound key
sees with binding enforcement on.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import click  # noqa: E402
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app  # noqa: E402
from novafabric.server import api_keys, key_binding, webhooks, workspace_store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ApiKeysConfig, ServerConfig  # noqa: E402

runner = CliRunner()
_BASE = "http://nova.test"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.delenv("NOVA_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "200")
    # Never fall back to the developer's real `nova login` credentials.
    monkeypatch.setattr("novafabric.cli.login.get_token", lambda url: None)
    key_binding._audit_window.clear()  # noqa: SLF001 — isolate the window per test


class _Server:
    """A real server over one registry, wired behind ``httpx.get``."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, enforce: bool = True
    ) -> None:
        self.db = tmp_path / "registry.db"
        org = workspace_store.create_org("acme", "Acme", "t", db_path=self.db)
        self.org_id = org["id"]
        self.ws = {
            slug: workspace_store.create_workspace(
                org["id"], slug, f"{slug} team", "t", db_path=self.db
            )["id"]
            for slug in ("ml", "other")
        }
        workspace_store.add_membership(
            "eve@acme.test", "workspace", self.ws["ml"], "writer", "t", db_path=self.db
        )
        workspace_store.create_service_account("ci-bot", "CI", "t", db_path=self.db)
        self.hook = {
            slug: webhooks.create_webhook(
                f"https://hooks.example.com/{slug}?token=sekret",
                actor="t",
                workspace=slug,
                allow_internal_targets=True,
                db_path=self.db,
            )[1]["hook_id"]
            for slug in ("ml", "other")
        }
        for n in range(3):
            webhooks.insert_delivery(
                self.hook["ml"],
                event_id=f"ev-{n}",
                event_type="capsule.ingested",
                payload=json.dumps({"run_id": "payload-marker"}),
                status="delivered",
                db_path=self.db,
            )
        self.client = TestClient(
            create_app(
                ServerConfig(
                    db_path=str(self.db),
                    api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
                )
            ),
            raise_server_exceptions=False,
        )
        self.gets: list[dict[str, Any]] = []

        def _get(url: str, headers: dict[str, str], params: Any, timeout: float) -> httpx.Response:
            self.gets.append({"url": url, "headers": dict(headers), "params": params})
            assert url.startswith(_BASE)
            return self.client.get(url[len(_BASE) :], headers=headers, params=params)

        monkeypatch.setattr(httpx, "get", _get)

    def key(self, roles: list[str], workspace: str | None = None) -> str:
        return api_keys.create_key(
            "svc", roles, actor="t", workspace=workspace, db_path=self.db
        )[0]

    def body(self, path: str, token: str) -> Any:
        return self.client.get(path, headers={"Authorization": f"Bearer {token}"}).json()


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Server:
    return _Server(tmp_path, monkeypatch)


def _nova(*args: str, token: str | None = None) -> Any:
    argv = ["server", *args, "--server", _BASE]
    if token is not None:
        argv += ["--token", token]
    return runner.invoke(app, argv)


def _commands(server: _Server) -> dict[str, tuple[list[str], str]]:
    """Every read command with the route its ``--json`` answer must equal."""
    ml, hook = server.ws["ml"], server.hook["ml"]
    return {
        "workspace list": (["workspace", "list"], "/v0/workspaces"),
        "workspace show": (["workspace", "show", ml], f"/v0/workspaces/{ml}"),
        "service-account list": (["service-account", "list"], "/v0/service-accounts"),
        "webhook list": (["webhook", "list"], "/v0/webhooks"),
        "webhook deliveries": (
            ["webhook", "deliveries", hook],
            f"/v0/webhooks/{hook}/deliveries",
        ),
    }


_NAMES = (
    "workspace list",
    "workspace show",
    "service-account list",
    "webhook list",
    "webhook deliveries",
)


@pytest.mark.parametrize("name", _NAMES)
def test_json_is_the_servers_answer_unchanged(server: _Server, name: str) -> None:
    args, path = _commands(server)[name]
    token = server.key(["admin"])

    result = _nova(*args, "--json", token=token)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == server.body(path, token)


def test_workspace_list_and_show_name_the_workspaces_and_members(server: _Server) -> None:
    token = server.key(["admin"])

    listed = _nova("workspace", "list", token=token)
    shown = _nova("workspace", "show", server.ws["ml"], token=token)

    assert listed.exit_code == 0 and shown.exit_code == 0, listed.output + shown.output
    assert server.ws["ml"] in listed.output and server.ws["other"] in listed.output
    assert "eve@acme.test" in shown.output and "writer" in shown.output


def test_workspace_list_can_be_limited_to_one_organization(server: _Server) -> None:
    result = _nova("workspace", "list", "--org", "no-such-org", token=server.key(["admin"]))

    assert result.exit_code == 0, result.output
    assert "No workspaces." in result.output
    assert server.gets[-1]["params"] == {"org_id": "no-such-org"}


def test_service_account_list_names_the_accounts(server: _Server) -> None:
    result = _nova("service-account", "list", token=server.key(["admin"]))

    assert result.exit_code == 0, result.output
    assert "ci-bot" in result.output


def test_webhook_list_shows_the_masked_target(server: _Server) -> None:
    result = _nova("webhook", "list", token=server.key(["auditor"]))

    assert result.exit_code == 0, result.output
    assert server.hook["ml"] in result.output
    assert "sekret" not in result.output


def test_deliveries_leave_the_payload_out_and_name_the_next_page(server: _Server) -> None:
    token = server.key(["auditor"])

    first = _nova("webhook", "deliveries", server.hook["ml"], "--limit", "2", token=token)

    assert first.exit_code == 0, first.output
    assert "delivered" in first.output
    assert "payload-marker" not in first.output
    assert "--cursor" in first.output
    cursor = first.output.split("--cursor")[1].split()[0]
    second = _nova(
        "webhook", "deliveries", server.hook["ml"], "--limit", "2", "--cursor", cursor,
        "--status", "delivered", token=token,
    )
    assert second.exit_code == 0, second.output
    assert "--cursor" not in second.output


@pytest.mark.parametrize("name", _NAMES)
def test_a_reader_is_refused(server: _Server, name: str) -> None:
    args, _ = _commands(server)[name]

    result = _nova(*args, token=server.key(["reader"]))

    assert result.exit_code == 1, result.output
    assert "403" in result.output
    assert "eve@acme.test" not in result.output and "ci-bot" not in result.output


def test_an_auditor_reads_webhooks_and_no_admin_list(server: _Server) -> None:
    token = server.key(["auditor"])

    assert _nova("webhook", "list", token=token).exit_code == 0
    assert _nova("workspace", "list", token=token).exit_code == 1
    assert _nova("service-account", "list", token=token).exit_code == 1


def test_a_workspace_bound_key_sees_only_its_own_workspace(server: _Server) -> None:
    token = server.key(["admin", "auditor"], workspace="ml")

    own = _nova("workspace", "show", server.ws["ml"], token=token)
    hooks = _nova("webhook", "list", "--json", token=token)

    assert own.exit_code == 0, own.output
    assert [h["hook_id"] for h in json.loads(hooks.stdout)["webhooks"]] == [server.hook["ml"]]
    for refused in (
        ("workspace", "show", server.ws["other"]),
        ("workspace", "list"),
        ("service-account", "list"),
        ("webhook", "deliveries", server.hook["other"]),
    ):
        result = _nova(*refused, token=token)
        assert result.exit_code == 1, f"{refused}: {result.output}"
        assert "403" in result.output


def test_the_binding_limit_is_stated_in_the_help() -> None:
    """With enforcement off (the default) a bound key is not restricted; the help says so."""
    for group in ("workspace", "service-account", "webhook"):
        text = " ".join(runner.invoke(app, ["server", group, "--help"]).output.split())
        assert "enforce_workspace_binding" in text, group


@pytest.mark.parametrize("name", _NAMES)
def test_without_server_it_is_a_usage_error(server: _Server, name: str) -> None:
    args, _ = _commands(server)[name]

    result = runner.invoke(app, ["server", *args])

    assert result.exit_code == 2
    assert server.gets == []


def test_a_server_that_is_not_a_url_is_a_usage_error(server: _Server) -> None:
    result = runner.invoke(app, ["server", "workspace", "list", "--server", "nova.test"])

    assert result.exit_code == 2
    assert server.gets == []


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "a?b"])
def test_an_id_that_would_change_the_route_is_a_usage_error(server: _Server, bad: str) -> None:
    result = _nova("workspace", "show", bad, token=server.key(["admin"]))

    assert result.exit_code == 2, result.output
    assert server.gets == []


def test_the_token_comes_from_the_option_then_the_environment_then_login(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    option, env, stored = (server.key(["admin"]) for _ in range(3))
    monkeypatch.setattr("novafabric.cli.login.get_token", lambda url: stored)

    _nova("workspace", "list")
    monkeypatch.setenv("NOVA_ADMIN_TOKEN", env)
    _nova("workspace", "list")
    _nova("workspace", "list", token=option)

    sent = [g["headers"]["Authorization"] for g in server.gets]
    assert sent == [f"Bearer {stored}", f"Bearer {env}", f"Bearer {option}"]


def _answer(monkeypatch: pytest.MonkeyPatch, response: httpx.Response | Exception) -> None:
    def _get(*args: Any, **kwargs: Any) -> httpx.Response:
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(httpx, "get", _get)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>sign in</html>"),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, json={"workspaces": ["not-a-row"], "truncated": False}),
        httpx.Response(302, headers={"Location": "https://elsewhere.test/"}),
        httpx.ConnectError("refused"),
    ],
)
@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_an_answer_that_is_not_the_list_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, response: Any, flag: list[str]
) -> None:
    _answer(monkeypatch, response)

    result = _nova("workspace", "list", *flag, token="t0k3n")

    assert result.exit_code == 1, result.output
    assert "No workspaces." not in result.output
    assert "t0k3n" not in result.output


def test_a_password_in_the_server_url_is_not_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, httpx.ConnectError("refused"))

    result = runner.invoke(
        app, ["server", "workspace", "list", "--server", "https://u:hunter2@nova.test"]
    )

    assert result.exit_code == 1
    assert "hunter2" not in result.output


def test_a_name_from_the_server_is_not_read_as_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    row = {
        "id": "a1",
        "name": "[red]x[/red]\x1b[2J",
        "description": "",
        "created_by": "t",
        "created_at": "2026-01-01T00:00:00Z",
        "disabled": 0,
        "token_jti": None,
    }
    _answer(monkeypatch, httpx.Response(200, json={"service_accounts": [row], "truncated": True}))

    result = _nova("service-account", "list")

    assert result.exit_code == 0, result.output
    assert "[red]" in result.output
    assert "\x1b[2J" not in result.output
    assert "not all" in result.output.lower()


@pytest.mark.parametrize(
    ("url", "token", "warned"),
    [
        ("http://nova.example.com", "t0k3n", True),
        ("http://10.0.0.5:8000", "t0k3n", True),
        ("https://nova.example.com", "t0k3n", False),
        ("http://127.0.0.1:8000", "t0k3n", False),
        ("http://localhost:8000", "t0k3n", False),
        ("http://[::1]:8000", "t0k3n", False),
        ("http://nova.example.com", None, False),
    ],
)
def test_a_token_sent_unencrypted_to_another_machine_is_warned_about(
    monkeypatch: pytest.MonkeyPatch, url: str, token: str | None, warned: bool
) -> None:
    _answer(monkeypatch, httpx.Response(200, json={"workspaces": [], "truncated": False}))
    argv = ["server", "workspace", "list", "--json", "--server", url]

    result = runner.invoke(app, [*argv, "--token", token] if token else argv)

    assert result.exit_code == 0, result.output
    assert ("unencrypted" in result.stderr) is warned
    assert "t0k3n" not in result.output
    assert json.loads(result.stdout) == {"workspaces": [], "truncated": False}


def test_a_new_webhook_id_never_starts_with_a_hyphen(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = iter(["-a6QDiGt", "c6QDiGtA"])
    real = secrets.token_urlsafe
    monkeypatch.setattr(
        webhooks.secrets, "token_urlsafe", lambda n: next(drawn) if n == 6 else real(n)
    )

    secret, record = webhooks.create_webhook(
        "https://hooks.example.com/new", actor="t", allow_internal_targets=True,
        db_path=server.db,
    )

    assert record["hook_id"] == "c6QDiGtA"
    assert secret.startswith("nvwh_c6QDiGtA_")


@pytest.mark.parametrize("old_id", ["-a6QDiGt", "_a6QDiGt"])
def test_an_older_webhook_id_that_starts_with_a_sign_is_read_after_two_dashes(
    server: _Server, old_id: str
) -> None:
    # Earlier releases could give such an id.
    with sqlite3.connect(server.db) as conn:
        for table in ("webhooks", "webhook_deliveries"):
            conn.execute(
                f"UPDATE {table} SET hook_id = ? WHERE hook_id = ?",  # noqa: S608
                (old_id, server.hook["ml"]),
            )
    token = server.key(["auditor"])

    result = runner.invoke(
        app,
        ["server", "webhook", "deliveries", "--server", _BASE, "--token", token,
         "--", old_id],
    )

    assert result.exit_code == 0, result.output
    assert "delivered" in result.output


@pytest.mark.parametrize(
    "command",
    [["webhook", "deliveries"], ["api-key", "revoke"], ["api-key", "rotate"]],
    ids=" ".join,
)
def test_the_help_says_how_to_pass_an_id_that_starts_with_a_hyphen(command: list[str]) -> None:
    result = runner.invoke(app, ["server", *command, "--help"])

    # The help can be styled and boxed: compare the words alone.
    words = click.unstyle(result.output).replace("\u2502", " ").split()
    assert "starts with - goes last, after --" in " ".join(words)
