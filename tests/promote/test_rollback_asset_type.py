"""`nova rollback` changes one asset type only.

A name can be registered under several types. Rollback used to match by name
alone: with ``dataset support@0.9.0`` and then ``model support@1.0.0`` in
production, ``nova rollback support`` archived the model, recorded the dataset as
restored and left the model with no version in production.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app as cli_app
from novafabric.policy._models import PolicyDecision, PolicyInput
from novafabric.registry.service import (
    AmbiguousAssetTypeError,
    RollbackError,
    get_asset,
    promote_asset,
    register_asset,
    rollback_asset,
)
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

NAME = "support"
_BODY = {
    "model": "spec:\n  framework: pytorch\n  artifact_path: /tmp/support\n",
    "dataset": "",
}


class _AllowAll:
    """So that a refusal below is rollback's own, not the ``promote_direct`` gate's."""

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        return PolicyDecision(allow=True, reason="test allow", decision_id="t-allow")


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    monkeypatch.setattr("novafabric.registry.service.get_policy_engine", _AllowAll)
    return tmp_path / "reg.db"


def _register(db: Path, asset_type: str, version: str) -> None:
    spec_path = db.parent / f"{asset_type}-{version}.yaml"
    spec_path.write_text(
        f'novafabric_spec_version: "1"\nasset_type: {asset_type}\nname: {NAME}\n'
        f"version: {version}\n{_BODY[asset_type]}"
    )
    register_asset(validate_spec(spec_path), spec_path, db_path=db)


def _release(db: Path, asset_type: str, version: str) -> None:
    _register(db, asset_type, version)
    promote_asset(NAME, version, AssetStatus.production, "ci", db_path=db)


def _statuses(db: Path, *versions: str) -> list[str]:
    return [str(get_asset(NAME, v, db_path=db)["status"]) for v in versions]


def _roll(db: Path, to: str | None = None, **kwargs: Any) -> dict[str, Any]:
    return rollback_asset(NAME, to, actor="sre", db_path=db, **kwargs)


def test_two_types_in_production_are_refused(db: Path) -> None:
    _release(db, "dataset", "0.9.0")
    _release(db, "model", "1.0.0")

    with pytest.raises(AmbiguousAssetTypeError) as refused:
        _roll(db)

    assert refused.value.asset_types == ["dataset", "model"]
    assert "--type model" in str(refused.value)
    assert "dataset support@0.9.0" in str(refused.value)
    assert _statuses(db, "0.9.0", "1.0.0") == ["production", "production"]


def test_a_named_type_restores_only_that_type(db: Path) -> None:
    _release(db, "model", "0.8.0")
    _release(db, "dataset", "0.9.0")
    _release(db, "model", "1.0.0")

    result = _roll(db, asset_type="model")

    assert (result["asset_type"], result["archived_version"], result["restored_version"]) == (
        "model",
        "1.0.0",
        "0.8.0",
    )
    assert _statuses(db, "0.8.0", "0.9.0", "1.0.0") == ["production", "production", "archived"]


def test_another_types_production_history_is_never_chosen(db: Path) -> None:
    _release(db, "dataset", "0.9.0")
    promote_asset(NAME, "0.9.0", AssetStatus.archived, "ci", db_path=db)
    _release(db, "model", "1.0.0")

    with pytest.raises(RollbackError, match="No previous production version") as refused:
        _roll(db)

    assert refused.value.versions == []
    assert _statuses(db, "0.9.0", "1.0.0") == ["archived", "production"]


def test_the_target_version_gives_the_type(db: Path) -> None:
    _release(db, "dataset", "0.8.0")
    _release(db, "dataset", "0.9.0")
    _release(db, "model", "1.0.0")

    result = _roll(db, "0.8.0")

    assert (result["asset_type"], result["archived_version"]) == ("dataset", "0.9.0")
    assert _statuses(db, "0.8.0", "0.9.0", "1.0.0") == ["production", "archived", "production"]


def test_a_target_of_a_type_with_nothing_in_production_is_refused(db: Path) -> None:
    _register(db, "dataset", "0.9.0")
    _release(db, "model", "1.0.0")

    with pytest.raises(RollbackError, match="No current production version found for dataset"):
        _roll(db, "0.9.0")

    assert _statuses(db, "0.9.0", "1.0.0") == ["development", "production"]


def test_a_target_of_another_type_than_named_is_refused(db: Path) -> None:
    _release(db, "dataset", "0.9.0")
    _release(db, "model", "1.0.0")

    with pytest.raises(RollbackError, match="is of type dataset, not model"):
        _roll(db, "0.9.0", asset_type="model")

    assert _statuses(db, "0.9.0", "1.0.0") == ["production", "production"]


def test_a_type_with_nothing_under_the_name_is_refused(db: Path) -> None:
    _release(db, "model", "1.0.0")

    with pytest.raises(RollbackError, match="No current production version found for prompt"):
        _roll(db, asset_type="prompt")

    assert _statuses(db, "1.0.0") == ["production"]


def test_one_type_in_production_needs_no_type(db: Path) -> None:
    _register(db, "dataset", "0.1.0")
    _release(db, "model", "1.0.0")
    _release(db, "model", "2.0.0")

    result = _roll(db)

    assert (result["asset_type"], result["restored_version"]) == ("model", "1.0.0")
    assert _statuses(db, "0.1.0") == ["development"]


class TestCli:
    def test_the_refusal_says_how_to_name_the_type(self, db: Path) -> None:
        _release(db, "dataset", "0.9.0")
        _release(db, "model", "1.0.0")

        result = CliRunner().invoke(cli_app, ["rollback", NAME, "--db", str(db)])

        assert result.exit_code == 1, result.output
        assert "nova rollback support --type dataset" in result.output
        assert "nova rollback support --type model" in result.output

    def test_the_output_shows_the_type(self, db: Path) -> None:
        _release(db, "model", "0.8.0")
        _release(db, "dataset", "0.9.0")
        _release(db, "model", "1.0.0")

        result = CliRunner().invoke(
            cli_app, ["rollback", NAME, "--type", "model", "--db", str(db)]
        )

        assert result.exit_code == 0, result.output
        assert "Type" in result.output
        assert "model" in result.output

    def test_an_unknown_type_is_a_usage_error(self, db: Path) -> None:
        result = CliRunner().invoke(
            cli_app, ["rollback", NAME, "--type", "banana", "--db", str(db)]
        )

        assert result.exit_code == 2, result.output


class TestServe:
    def _post(self, db: Path, **body: object) -> Any:
        pytest.importorskip("fastapi")
        from fastapi.testclient import TestClient

        from novafabric.serve.app import create_app

        token = "rollback-type-test-token-123456"
        capsules = db.parent / "runs"
        capsules.mkdir(exist_ok=True)
        app = create_app(token=token, capsule_dir=capsules, db_path=db, static_dir=None)
        with TestClient(app) as client:
            return client.post(
                f"/api/assets/{NAME}/rollback",
                headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
                json={"confirmed": True, **body},
            )

    def test_two_types_in_production_answer_409(self, db: Path) -> None:
        _release(db, "dataset", "0.9.0")
        _release(db, "model", "1.0.0")

        refused = self._post(db)

        assert refused.status_code == 409, refused.text
        assert "asset_type" in refused.json()["detail"]
        assert _statuses(db, "0.9.0", "1.0.0") == ["production", "production"]

    def test_asset_type_names_the_type(self, db: Path) -> None:
        _release(db, "model", "0.8.0")
        _release(db, "dataset", "0.9.0")
        _release(db, "model", "1.0.0")

        done = self._post(db, asset_type="model")

        assert done.status_code == 200, done.text
        assert done.json()["result"]["asset_type"] == "model"

    def test_an_unknown_asset_type_is_refused(self, db: Path) -> None:
        assert self._post(db, asset_type="banana").status_code == 422
