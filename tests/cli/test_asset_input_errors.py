"""Bad asset input is refused with one line: no traceback, no false success."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help
from fastapi.testclient import TestClient
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.registry.service import list_assets, register_asset, unregister_asset
from novafabric.serve.app import create_app
from novafabric.spec.validator import SpecValidationError, validate_spec

runner = CliRunner()

_SPEC = "novafabric_spec_version: '1'\nasset_type: tool\nname: {name}\nversion: 1.0.0\n"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    monkeypatch.chdir(tmp_path)


def _spec(tmp_path: Path, extra: str = "", name: str = "thing") -> Path:
    path = tmp_path / "spec.yaml"
    path.write_text(_SPEC.format(name=name) + extra, encoding="utf-8")
    return path


def _register(tmp_path: Path, name: str = "thing") -> None:
    path = _spec(tmp_path, name=name)
    register_asset(validate_spec(path), path)


def _comment(subject: str, *extra: str) -> Result:
    return runner.invoke(
        app, ["comment", "add", "--subject", subject, "--body", "note", *extra]
    )


# -- values JSON cannot store ------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        "extensions: {a: !!binary /w==}\n",
        "extensions: {a: {b: [!!binary /w==]}}\n",
    ],
)
def test_a_value_json_cannot_store_fails_validation(tmp_path: Path, extra: str) -> None:
    with pytest.raises(SpecValidationError, match="cannot be stored as JSON"):
        validate_spec(_spec(tmp_path, extra))


def test_binary_data_that_is_text_is_still_accepted(tmp_path: Path) -> None:
    path = _spec(tmp_path, "extensions: {a: !!binary aGVsbG8=}\n")

    register_asset(validate_spec(path), path)

    assert "hello" in list_assets(None, None)[0]["spec_json"]


def test_register_refuses_it_without_a_traceback(tmp_path: Path) -> None:
    path = _spec(tmp_path, "extensions: {a: !!binary /w==}\n")

    result = runner.invoke(app, ["register", str(path)])

    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), result.exception
    assert list_assets(None, None) == []


def test_the_server_answers_422_for_it(tmp_path: Path) -> None:
    web = create_app(
        capsule_dir=tmp_path / "runs",
        token="t" * 32,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    body = {
        "spec_yaml": _SPEC.format(name="thing") + "extensions: {a: !!binary /w==}\n",
        "confirmed": True,
    }
    with TestClient(web, base_url="http://127.0.0.1") as client:
        r = client.post(
            "/api/assets", json=body, headers={"Authorization": "Bearer " + "t" * 32}
        )

    assert r.status_code == 422, r.text


# -- comments on an asset ----------------------------------------------------


@pytest.mark.parametrize("name", ["thing", "org/thing"])
def test_the_kind_of_an_asset_subject_is_inferred(tmp_path: Path, name: str) -> None:
    _register(tmp_path, name)

    result = _comment(f"asset://tool/{name}@1.0.0")

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    "subject",
    [
        "asset://tool/nope@9.9.9",
        "asset://tool/thing@9.9.9",
        "asset://agent/thing@1.0.0",
        "asset://tool/thing",
        "asset://thing@1.0.0",
        "asset://",
    ],
)
def test_a_subject_that_names_no_asset_is_refused(tmp_path: Path, subject: str) -> None:
    _register(tmp_path)

    result = _comment(subject, "--kind", "asset")
    listed = runner.invoke(app, ["comment", "list", "--subject", subject])

    assert result.exit_code == 2, result.output
    assert "appended" not in result.output
    assert "pydantic" not in result.output
    assert "(no comments)" in listed.output


def test_a_kind_that_contradicts_the_subject_is_refused(tmp_path: Path) -> None:
    _register(tmp_path)

    result = _comment("asset://tool/thing@1.0.0", "--kind", "capsule")

    assert result.exit_code == 2
    assert "--kind capsule does not match" in result.output


def test_a_thread_on_an_unregistered_asset_can_be_retracted(tmp_path: Path) -> None:
    _register(tmp_path)
    subject = "asset://tool/thing@1.0.0"
    first = _comment(subject, "--json")
    comment_id = json.loads(first.output)["comment_id"]
    unregister_asset("thing", "1.0.0", actor="test")

    fresh = _comment(subject)
    result = _comment(subject, "--tombstone", "--reply-to", comment_id)

    assert fresh.exit_code == 2, fresh.output
    assert result.exit_code == 0, result.output


def test_an_invalid_field_is_reported_in_one_line(tmp_path: Path) -> None:
    _register(tmp_path)

    result = _comment("asset://tool/thing@1.0.0", "--reply-to", "not-a-ulid")

    assert result.exit_code == 2
    assert "invalid comment:" in result.output
    assert "in_reply_to is not a valid ULID" in result.output
    assert "errors.pydantic.dev" not in result.output


# -- nova list filters -------------------------------------------------------


@pytest.mark.parametrize("stale", [[], ["--stale"]])
@pytest.mark.parametrize(
    ("option", "value"), [("--status", "prodution"), ("--type", "llm-agent")]
)
def test_an_unknown_filter_value_is_refused(
    option: str, value: str, stale: list[str]
) -> None:
    result = runner.invoke(app, ["list", option, value, *stale])

    assert result.exit_code == 2
    assert "is not one of" in result.output
    assert "No assets found" not in result.output


def test_known_and_empty_filter_values_are_accepted(tmp_path: Path) -> None:
    _register(tmp_path)

    matched = runner.invoke(app, ["list", "--type", "tool", "--status", "development"])
    unfiltered = runner.invoke(app, ["list", "--type", ""])
    none = runner.invoke(app, ["list", "--type", "agent"])

    assert "thing" in matched.output
    assert "thing" in unfiltered.output
    assert none.exit_code == 0
    assert "No assets found" in none.output


def test_the_help_example_names_a_real_type() -> None:
    result = runner.invoke(app, ["list", "--help"])

    assert_flag_in_help(result, "--type agent")
