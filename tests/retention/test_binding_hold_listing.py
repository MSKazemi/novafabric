"""A binding's ``legal_hold`` is visible before a delete is tried.

The hold already refused deletes, purges and crypto-shreds, but ``nova hold list``,
``GET /api/holds`` and ``nova retention explain`` did not show it, so nobody could see
why a run was kept. A policy that cannot be read is reported as unknown, never as "no holds".
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()
HELD = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
FREE = "01M5JDD2Y0VKD0XK5YZ4CZNND9"
HOLD = {"hold_id": "binding:keeper/keep-trade", "registry": "keeper", "binding_id": "keep-trade"}
TOKEN = "binding-listing-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)
#: A selector value: what a binding matches is not part of any hold listing.
SELECTOR = "trade-desk-7"

KEEPER = f"""version: 1
registry: keeper
retention_days: 0
bindings:
  - id: keep-trade
    match:
      tag: {SELECTOR}
    window: P3650D
    action: purge
    legal_hold: true
"""

PLAIN = """version: 1
registry: plain
retention_days: 0
include_capture_capsules: true
bindings:
  - id: sweep-all
    match:
      age: PT0S
    window: P90D
    action: purge
"""

BROKEN = {
    "yaml": "bindings: [",
    "policy": KEEPER.replace("retention_days: 0", "retention_days: nonsense"),
    "binding": KEEPER.replace("window: P3650D", "window: nonsense"),
}


def _capsule(store: Path, run_id: str, tag: str) -> None:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run_id}\ncreated_at: '{OLD.isoformat()}'\nmetadata:\n  tags: {tag}\n"
    )


def _policy(home: Path, registry: str, text: str) -> Path:
    path = home / "registries" / registry / "retention-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH", "NOVAFABRIC_METADATA_DB_PATH"):
        monkeypatch.delenv(var, raising=False)
    _capsule(h / "capsules", HELD, SELECTOR)
    _capsule(h / "capsules", FREE, "other")
    _policy(h, "plain", PLAIN)
    return h


def _run(*args: str) -> Any:
    return runner.invoke(app, list(args), env={"COLUMNS": "400"})


def _explain(run_id: str, registry: str = "plain") -> dict[str, Any]:
    res = _run("retention", "explain", run_id, "--registry", registry, "--json")
    assert res.exit_code == 0, res.output
    payload: dict[str, Any] = json.loads(res.stdout)
    return payload


def _api_holds(home: Path, tmp_path: Path) -> dict[str, Any]:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    served = create_app(
        capsule_dir=home / "capsules", token=TOKEN, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(served) as client:
        res = client.get("/api/holds", headers=HEADERS)
    assert res.status_code == 200, res.text
    assert SELECTOR not in res.text
    payload: dict[str, Any] = res.json()
    return payload


# ---------------------------------------------------------------------------
# nova retention explain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("registry", ["keeper", "plain"])
def test_explain_names_the_binding_that_holds_the_run(home: Path, registry: str) -> None:
    _policy(home, "keeper", KEEPER)
    payload = _explain(HELD, registry)
    assert payload["binding_holds"] == [HOLD]
    assert payload["binding_holds_unknown"] == []
    assert payload["active_legal_holds"] == []
    res = _run("retention", "explain", HELD, "--registry", registry)
    assert res.exit_code == 0, res.output
    assert HOLD["hold_id"] in res.output
    assert "Held by a retention binding" in res.output


def test_explain_reports_no_binding_hold_for_a_run_that_no_binding_matches(home: Path) -> None:
    _policy(home, "keeper", KEEPER)
    payload = _explain(FREE)
    assert payload["binding_holds"] == []
    assert payload["binding_holds_unknown"] == []
    res = _run("retention", "explain", FREE, "--registry", "plain")
    assert "Held by a retention binding" not in res.output
    assert "unknown" not in res.output


@pytest.mark.parametrize("damage", sorted(BROKEN))
def test_explain_reports_an_unreadable_policy_of_another_registry_as_unknown(
    home: Path, damage: str
) -> None:
    _policy(home, "keeper", BROKEN[damage])
    payload = _explain(HELD)
    assert payload["binding_holds"] == []
    assert [u["registry"] for u in payload["binding_holds_unknown"]] == ["keeper"]
    res = _run("retention", "explain", HELD, "--registry", "plain")
    assert res.exit_code == 0, res.output
    assert "Binding holds unknown" in res.output


def test_explain_keeps_the_readable_holds_beside_an_unreadable_policy(home: Path) -> None:
    _policy(home, "keeper", KEEPER)
    _policy(home, "other", BROKEN["yaml"])
    payload = _explain(HELD)
    assert payload["binding_holds"] == [HOLD]
    assert [u["registry"] for u in payload["binding_holds_unknown"]] == ["other"]


# ---------------------------------------------------------------------------
# nova hold list
# ---------------------------------------------------------------------------


def test_hold_list_shows_binding_holds_in_their_own_section(home: Path) -> None:
    _policy(home, "keeper", KEEPER)
    res = _run("hold", "list", "keeper")
    assert res.exit_code == 0, res.output
    assert "No active registry holds." in res.output
    assert "Retention binding holds" in res.output
    assert HOLD["hold_id"] in res.output
    assert "retention-policy.yaml" in res.output
    assert SELECTOR not in res.output
    assert "No active holds." not in res.output


def test_hold_list_shows_both_kinds_of_hold(home: Path) -> None:
    _policy(home, "keeper", KEEPER)
    assert _run("hold", "create", "keeper", "--reason", "exam").exit_code == 0
    res = _run("hold", "list", "keeper")
    assert res.exit_code == 0, res.output
    assert "exam" in res.output
    assert HOLD["hold_id"] in res.output
    assert "No active" not in res.output


def test_hold_list_stays_with_the_registry_it_was_asked_about(home: Path) -> None:
    _policy(home, "keeper", KEEPER)
    res = _run("hold", "list", "plain")
    assert res.exit_code == 0, res.output
    assert res.output.strip() == "No active holds."


@pytest.mark.parametrize(
    "off", ["legal_hold: false", "legal_hold: true\n    enabled: false"]
)
def test_hold_list_shows_nothing_for_a_binding_that_does_not_hold(home: Path, off: str) -> None:
    _policy(home, "keeper", KEEPER.replace("legal_hold: true", off))
    res = _run("hold", "list", "keeper")
    assert res.output.strip() == "No active holds."


@pytest.mark.parametrize("damage", sorted(BROKEN))
def test_hold_list_never_says_no_holds_when_the_policy_cannot_be_read(
    home: Path, damage: str
) -> None:
    _policy(home, "keeper", BROKEN[damage])
    res = _run("hold", "list", "keeper")
    assert res.exit_code == 0, res.output
    assert "No active holds." not in res.output
    assert "Binding holds unknown" in res.output


# ---------------------------------------------------------------------------
# GET /api/holds
# ---------------------------------------------------------------------------


def test_api_lists_binding_holds_apart_from_registry_holds(home: Path, tmp_path: Path) -> None:
    _policy(home, "keeper", KEEPER)
    payload = _api_holds(home, tmp_path)
    assert payload["total_active"] == 0
    assert payload["registries"] == []
    assert payload["binding_holds"] == [HOLD]
    assert payload["binding_holds_unknown"] == []


def test_api_reports_no_binding_hold_when_none_is_declared(home: Path, tmp_path: Path) -> None:
    payload = _api_holds(home, tmp_path)
    assert payload["binding_holds"] == []
    assert payload["binding_holds_unknown"] == []


@pytest.mark.parametrize("damage", sorted(BROKEN))
def test_api_reports_an_unreadable_policy_as_unknown_without_a_server_path(
    home: Path, tmp_path: Path, damage: str
) -> None:
    _policy(home, "keeper", BROKEN[damage])
    payload = _api_holds(home, tmp_path)
    assert payload["binding_holds"] == []
    (unknown,) = payload["binding_holds_unknown"]
    assert unknown["registry"] == "keeper"
    assert unknown["reason"] == "the retention policy cannot be read"
    assert str(home) not in json.dumps(unknown)


def test_api_reads_a_policy_kept_beside_the_capsule_store(home: Path, tmp_path: Path) -> None:
    store = tmp_path / "elsewhere" / "capsules"
    _capsule(store, HELD, SELECTOR)
    _policy(tmp_path / "elsewhere", "keeper", KEEPER)
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    served = create_app(
        capsule_dir=store, token=TOKEN, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(served) as client:
        payload = client.get("/api/holds", headers=HEADERS).json()
    assert payload["binding_holds"] == [HOLD]
