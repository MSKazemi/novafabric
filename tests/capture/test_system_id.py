"""The declared system identifier of a capsule (``system_id``, experimental).

An operator names the system a run belongs to, so that a comparison of two assessment
cycles can refuse evidence of another system. It is only ever what a flag, an argument
or an environment variable said; nothing derives it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture.system_id import (
    SYSTEM_ID_ENV_VAR,
    InvalidSystemIdError,
    resolve_system_id,
)
from novafabric.cli.main import app

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "fixtures" / "capsule-system-id"
PACKAGED = REPO / "src" / "novafabric" / "schemas" / "run-capsule.schema.json"
SCHEMA_COPIES = (
    PACKAGED,
    REPO / "schemas" / "run-capsule.schema.json",
    REPO / "ui" / "dashboard" / "src" / "data" / "schemas" / "run-capsule.schema.json",
)
NAME = "support-agent (EU)"


@pytest.fixture(autouse=True)
def _no_ambient_system_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SYSTEM_ID_ENV_VAR, raising=False)


def _errors(name: str) -> list[str]:
    validator = jsonschema.Draft202012Validator(json.loads(PACKAGED.read_text()))
    manifest = json.loads((FIXTURES / f"{name}.json").read_text())
    return [error.message for error in validator.iter_errors(manifest)]


@pytest.mark.parametrize("name", sorted(p.stem for p in FIXTURES.glob("valid-*.json")))
def test_a_valid_fixture_validates(name: str) -> None:
    assert _errors(name) == []


@pytest.mark.parametrize("name", sorted(p.stem for p in FIXTURES.glob("invalid-*.json")))
def test_an_invalid_fixture_is_refused_for_the_identifier(name: str) -> None:
    validator = jsonschema.Draft202012Validator(json.loads(PACKAGED.read_text()))
    manifest = json.loads((FIXTURES / f"{name}.json").read_text())
    assert {tuple(e.absolute_path) for e in validator.iter_errors(manifest)} == {("system_id",)}


def test_the_fixture_sets_are_not_empty() -> None:
    assert len(list(FIXTURES.glob("valid-*.json"))) == 2
    assert len(list(FIXTURES.glob("invalid-*.json"))) == 4


def test_every_schema_copy_has_the_optional_field() -> None:
    for path in SCHEMA_COPIES:
        schema = json.loads(path.read_text())
        assert schema["properties"]["system_id"]["maxLength"] == 200, path
        assert "system_id" not in schema["required"], path


def test_the_flag_beats_the_environment_which_beats_the_argument() -> None:
    env = {SYSTEM_ID_ENV_VAR: "from-env"}
    assert resolve_system_id(cli_value="from-flag", sdk_value="from-sdk", environ=env) == "from-flag"
    assert resolve_system_id(sdk_value="from-sdk", environ=env) == "from-env"
    assert resolve_system_id(sdk_value="from-sdk", environ={}) == "from-sdk"
    assert resolve_system_id(environ={}) is None
    assert resolve_system_id(cli_value="  ", environ={SYSTEM_ID_ENV_VAR: ""}) is None


@pytest.mark.parametrize("value", ["a\nb", "a\n", "x" * 201, "a\x00"])
def test_an_explicit_value_that_is_no_identifier_is_an_error(value: str) -> None:
    with pytest.raises(InvalidSystemIdError):
        resolve_system_id(cli_value=value, environ={})
    with pytest.raises(InvalidSystemIdError):
        resolve_system_id(sdk_value=value, environ={})


def test_a_bad_environment_value_is_left_out_and_does_not_fall_through_to_an_error() -> None:
    env = {SYSTEM_ID_ENV_VAR: "a\nb"}
    assert resolve_system_id(environ=env) is None
    assert resolve_system_id(sdk_value="from-sdk", environ=env) == "from-sdk"


#: A key shape the built-in rules mask: 64 hexadecimal digits.
SECRET_SHAPED = "0123456789abcdef" * 4


def test_a_value_the_capsule_would_store_redacted_is_refused() -> None:
    for keywords in ({"cli_value": SECRET_SHAPED}, {"sdk_value": SECRET_SHAPED}):
        with pytest.raises(InvalidSystemIdError) as raised:
            resolve_system_id(**keywords, environ={})
        assert "redacted" in str(raised.value)
        assert SECRET_SHAPED not in str(raised.value)
    assert resolve_system_id(environ={SYSTEM_ID_ENV_VAR: SECRET_SHAPED}) is None
    # A digest that says it is one, and a UUID, are kept as they are.
    for kept in (f"sha256:{SECRET_SHAPED}", "550e8400-e29b-41d4-a716-446655440000"):
        assert resolve_system_id(cli_value=kept, environ={}) == kept


def test_an_ignored_secret_shaped_environment_value_is_not_repeated(
    caplog: pytest.LogCaptureFixture,
) -> None:
    resolve_system_id(environ={SYSTEM_ID_ENV_VAR: SECRET_SHAPED})
    assert SYSTEM_ID_ENV_VAR in caplog.text and "redacted" in caplog.text
    assert SECRET_SHAPED not in caplog.text


def _manifests(store: Path) -> list[dict[str, Any]]:
    return [yaml.safe_load(p.read_text()) for p in sorted(store.glob("*/capsule.yaml"))]


def _capture(store: Path, *flags: str) -> Any:
    return CliRunner().invoke(
        app, ["capture", "--output-dir", str(store), *flags, "--", sys.executable, "-c", "pass"]
    )


def test_nova_capture_records_the_flag(tmp_path: Path) -> None:
    result = _capture(tmp_path, "--system-id", NAME)

    assert result.exit_code == 0, result.output
    (manifest,) = _manifests(tmp_path)
    assert manifest["system_id"] == NAME
    jsonschema.Draft202012Validator(json.loads(PACKAGED.read_text())).validate(manifest)


def test_nova_capture_records_the_environment_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SYSTEM_ID_ENV_VAR, NAME)

    assert _capture(tmp_path).exit_code == 0
    assert _manifests(tmp_path)[0]["system_id"] == NAME


def test_without_a_source_the_manifest_has_no_identifier(tmp_path: Path) -> None:
    assert _capture(tmp_path).exit_code == 0
    assert "system_id" not in _manifests(tmp_path)[0]


def test_a_bad_flag_is_refused_before_anything_is_captured(tmp_path: Path) -> None:
    result = _capture(tmp_path / "store", "--system-id", "a\nb")

    assert result.exit_code == 2, result.output
    assert "--system-id" in result.output
    assert _manifests(tmp_path / "store") == []


def test_the_agent_decorator_records_its_argument(tmp_path: Path) -> None:
    from novafabric.sdk.agent import agent

    @agent("triage", "1.0", capsule_dir=tmp_path, system_id=NAME)
    def run() -> None: ...

    run()

    assert _manifests(tmp_path)[0]["system_id"] == NAME


def test_an_adapter_capsule_records_the_environment_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.adapters._capsule import begin_capture

    monkeypatch.setenv(SYSTEM_ID_ENV_VAR, NAME)
    capture = begin_capture(framework="langgraph", run_name="demo", data_dir=tmp_path)
    capture.finish()

    assert _manifests(tmp_path)[0]["system_id"] == NAME
