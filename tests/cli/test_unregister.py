"""Tests for nova unregister command (AI-7).

Covers:
- Service: removes asset row, eval_results, approvals
- Service: blocks staging/production/pending_approval without --force
- Service: --force allows deletion of active-lifecycle assets
- Service: raises AssetNotFoundError for missing assets
- Service: writes UNREGISTER audit entry
- CLI: success with --yes flag
- CLI: asset not found → exit 1
- CLI: blocked production → exit 1
- CLI: --force --yes on production → exit 0
"""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.audit import AuditEventType
from novafabric.audit._models import AuditEntry
from novafabric.cli.main import app
from novafabric.registry.service import (
    AssetNotFoundError,
    UnregisterBlockedError,
    get_asset,
    promote_asset,
    register_asset,
    unregister_asset,
)
from novafabric.registry.store import get_connection, init_schema
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

runner = CliRunner()

# ---------------------------------------------------------------------------
# Inline spec fixtures
# ---------------------------------------------------------------------------

_TOOL_YAML = """\
novafabric_spec_version: "1"
asset_type: tool
name: unreg-tool
version: 1.0.0
status: development
description: tool for unregister tests
spec:
  entrypoint: /run
"""


def _write_spec(tmp_path: Path, content: str, filename: str = "spec.yaml") -> Path:
    p = tmp_path / filename
    p.write_text(content)
    return p


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test_unreg.db"


@pytest.fixture
def audit_log_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log_path = tmp_path / "audit.log"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(log_path))
    return log_path


@pytest.fixture
def registered_tool(tmp_path: Path, db_path: Path) -> dict:
    spec_path = _write_spec(tmp_path, _TOOL_YAML)
    spec = validate_spec(spec_path)
    return register_asset(spec, spec_path, db_path=db_path)


# ---------------------------------------------------------------------------
# Service-level tests
# ---------------------------------------------------------------------------


class TestUnregisterAssetService:
    def test_removes_development_asset(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)
        with pytest.raises(AssetNotFoundError):
            get_asset("unreg-tool", "1.0.0", db_path=db_path)

    def test_nothing_is_deleted_when_the_audit_entry_cannot_be_written(
        self,
        registered_tool: dict,
        db_path: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A directory where the log file should be: every append fails.
        blocked = tmp_path / "audit-is-a-directory"
        blocked.mkdir()
        monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(blocked))

        with pytest.raises(OSError):
            unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)

        assert get_asset("unreg-tool", "1.0.0", db_path=db_path)["name"] == "unreg-tool"

    def test_cli_reports_an_unwritable_audit_log_without_a_traceback(
        self,
        registered_tool: dict,
        db_path: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        blocked = tmp_path / "audit-is-a-directory"
        blocked.mkdir()
        monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(blocked))

        result = runner.invoke(
            app, ["unregister", "unreg-tool@1.0.0", "--yes", "--db", str(db_path)]
        )

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "Not unregistered" in result.output

    def test_removes_eval_results(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        asset_id = registered_tool["id"]
        conn = get_connection(db_path)
        init_schema(conn)
        import uuid
        from datetime import datetime, timezone

        conn.execute(
            "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), asset_id, "smoke", 1, "{}", datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        conn.close()

        unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)

        conn2 = get_connection(db_path)
        row = conn2.execute(
            "SELECT id FROM eval_results WHERE asset_id = ?", (asset_id,)
        ).fetchone()
        conn2.close()
        assert row is None

    def test_removes_approvals(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        conn = get_connection(db_path)
        init_schema(conn)
        import uuid
        from datetime import datetime, timezone

        conn.execute(
            "INSERT INTO approvals (approval_id, asset_name, asset_version, approver, approved_at, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(uuid.uuid4()),
                "unreg-tool",
                "1.0.0",
                "approver-x",
                datetime.now(timezone.utc).isoformat(),
                "",
            ),
        )
        conn.commit()
        conn.close()

        unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)

        conn2 = get_connection(db_path)
        row = conn2.execute(
            "SELECT approval_id FROM approvals WHERE asset_name = ? AND asset_version = ?",
            ("unreg-tool", "1.0.0"),
        ).fetchone()
        conn2.close()
        assert row is None

    def test_blocks_production_without_force(
        self, tmp_path: Path, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        promote_asset("unreg-tool", "1.0.0", AssetStatus.production, "tester", db_path=db_path)
        with pytest.raises(UnregisterBlockedError, match="production"):
            unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)

    def test_blocks_staging_without_force(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        promote_asset("unreg-tool", "1.0.0", AssetStatus.staging, "tester", db_path=db_path)
        with pytest.raises(UnregisterBlockedError, match="staging"):
            unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)

    def test_force_allows_production(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        promote_asset("unreg-tool", "1.0.0", AssetStatus.production, "tester", db_path=db_path)
        result = unregister_asset(
            "unreg-tool", "1.0.0", actor="tester", force=True, db_path=db_path
        )
        assert result["name"] == "unreg-tool"
        with pytest.raises(AssetNotFoundError):
            get_asset("unreg-tool", "1.0.0", db_path=db_path)

    def test_missing_asset_raises(self, db_path: Path, audit_log_path: Path) -> None:
        with pytest.raises(AssetNotFoundError, match="not found"):
            unregister_asset("ghost", "9.9.9", actor="tester", db_path=db_path)

    def test_writes_audit_entry(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        unregister_asset("unreg-tool", "1.0.0", actor="audit-tester", db_path=db_path)

        entries = [
            AuditEntry.model_validate_json(line)
            for line in audit_log_path.read_text().splitlines()
            if line.strip()
        ]
        unreg_entries = [e for e in entries if e.event_type == AuditEventType.UNREGISTER]
        assert len(unreg_entries) == 1
        entry = unreg_entries[0]
        assert entry.actor == "audit-tester"
        assert entry.resource_id == "unreg-tool@1.0.0"
        assert entry.details["status_at_deletion"] == "development"
        assert entry.details["forced"] is False

    def test_archived_asset_is_allowed(
        self, registered_tool: dict, db_path: Path, audit_log_path: Path
    ) -> None:
        promote_asset("unreg-tool", "1.0.0", AssetStatus.archived, "tester", db_path=db_path)
        result = unregister_asset("unreg-tool", "1.0.0", actor="tester", db_path=db_path)
        assert result["name"] == "unreg-tool"
        assert result["status"] == "archived"


# ---------------------------------------------------------------------------
# CLI-level tests
# ---------------------------------------------------------------------------


class TestUnregisterCLI:
    def _register(self, tmp_path: Path, db_path: Path) -> None:
        spec_path = _write_spec(tmp_path, _TOOL_YAML)
        spec = validate_spec(spec_path)
        register_asset(spec, spec_path, db_path=db_path)

    def test_cli_success_with_yes_flag(
        self,
        tmp_path: Path,
        db_path: Path,
        audit_log_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._register(tmp_path, db_path)
        monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db_path))
        result = runner.invoke(app, ["unregister", "unreg-tool@1.0.0", "--yes"])
        assert result.exit_code == 0, result.output
        assert "unreg-tool" in result.output

    def test_cli_asset_not_found(
        self,
        db_path: Path,
        audit_log_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db_path))
        result = runner.invoke(app, ["unregister", "ghost@9.9.9", "--yes"])
        assert result.exit_code == 1
        assert "Not found" in result.output

    def test_cli_blocked_production(
        self,
        tmp_path: Path,
        db_path: Path,
        audit_log_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._register(tmp_path, db_path)
        promote_asset("unreg-tool", "1.0.0", AssetStatus.production, "tester", db_path=db_path)
        monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db_path))
        result = runner.invoke(app, ["unregister", "unreg-tool@1.0.0", "--yes"])
        assert result.exit_code == 1
        assert "Blocked" in result.output

    def test_cli_force_overrides_block(
        self,
        tmp_path: Path,
        db_path: Path,
        audit_log_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._register(tmp_path, db_path)
        promote_asset("unreg-tool", "1.0.0", AssetStatus.production, "tester", db_path=db_path)
        monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db_path))
        result = runner.invoke(app, ["unregister", "unreg-tool@1.0.0", "--force", "--yes"])
        assert result.exit_code == 0, result.output
        assert "Unregistered" in result.output

    def test_cli_missing_version_in_ref(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_path: Path,
        audit_log_path: Path,
    ) -> None:
        monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db_path))
        result = runner.invoke(app, ["unregister", "unreg-tool", "--yes"])
        assert result.exit_code == 1
        assert "name@version" in result.output


# ---------------------------------------------------------------------------
# Dependents, and what the lineage graph says afterwards
# ---------------------------------------------------------------------------


def _register_pair(tmp_path: Path) -> None:
    user = _TOOL_YAML.replace("unreg-tool", "unreg-user") + (
        'dependencies: ["unreg-tool@1.0.0"]\n'
    )
    for name, text in (("base", _TOOL_YAML), ("user", user)):
        spec = _write_spec(tmp_path, text, f"{name}.yaml")
        assert runner.invoke(app, ["register", str(spec)]).exit_code == 0


def test_cli_unregister_names_the_dependents(tmp_path: Path) -> None:
    _register_pair(tmp_path)

    leaf = runner.invoke(app, ["unregister", "unreg-user@1.0.0", "--yes"])
    again = runner.invoke(app, ["register", str(tmp_path / "user.yaml")])
    base = runner.invoke(app, ["unregister", "unreg-tool@1.0.0", "--yes"])

    assert again.exit_code == 0
    assert (leaf.exit_code, base.exit_code) == (0, 0)
    assert "Warning" not in leaf.output
    assert "1 registered asset(s) depend on unreg-tool@1.0.0: unreg-user@1.0.0" in base.stderr


def test_blast_radius_says_that_an_asset_was_deleted(tmp_path: Path) -> None:
    _register_pair(tmp_path)
    args = ["lineage", "blast-radius", "unreg-tool@1.0.0"]
    before = runner.invoke(app, args)
    runner.invoke(app, ["unregister", "unreg-tool@1.0.0", "--yes"])
    after = runner.invoke(app, [*args, "--output", "json"])

    assert "deleted" not in before.output
    assert after.exit_code == 0
    assert "local:unreg-tool@1.0.0 was deleted from the registry" in after.stderr
    assert "deleted" not in after.stdout


def test_inspect_shows_description_dependencies_and_external_refs(tmp_path: Path) -> None:
    text = _TOOL_YAML.replace("tool for unregister tests", '"a [red]bold[/red] tool"') + (
        'dependencies: ["other@2.0.0"]\nexternal_refs:\n  mlflow: "runs:/[bold]abc"\n'
    )
    runner.invoke(app, ["register", str(_write_spec(tmp_path, text))])

    result = runner.invoke(app, ["inspect", "unreg-tool@1.0.0"])

    assert result.exit_code == 0
    assert "a [red]bold[/red] tool" in result.output
    assert "other@2.0.0" in result.output
    assert "runs:/[bold]abc" in result.output
