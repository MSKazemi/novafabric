"""Empty, damaged and non-UTF-8 input to the long-running and setup commands.

``"\\udcff"`` is how Python hands over an argument byte that is not UTF-8.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric import _paths
from novafabric.cli.main import app

runner = CliRunner()

NOT_UTF8 = "\udcff\udcfe"
GARBAGE = b"{not: [valid\x00\x01\n"


def _no_listener(*args: object, **kwargs: object) -> None:
    raise AssertionError("the command started a long-running loop on bad input")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    for name in (
        "NOVAFABRIC_SERVER_TOKEN",
        "NOVAFABRIC_SERVE_TOKEN",
        "NOVAFABRIC_POSTGRES_DSN",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_SESSION_ID",
        "NOVA_NATS_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "home" / "nf").mkdir(parents=True)
    # A regression must fail the test, not leave a listener running.
    monkeypatch.setattr(
        "novafabric.lineage.consumer.LineageConsumer.run_from_nats", _no_listener
    )
    try:
        import uvicorn
    except ImportError:
        return
    monkeypatch.setattr(uvicorn, "run", _no_listener)


def _refused(args: list[str], code: int, *words: str) -> str:
    result = runner.invoke(app, args)
    assert result.exit_code == code, (result.output, result.exception)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    for word in words:
        assert word in result.output, result.output
    return result.output


@pytest.mark.parametrize("host", [NOT_UTF8, "a..b"])
def test_server_start_refuses_a_host_that_cannot_be_a_name(host: str) -> None:
    pytest.importorskip("uvicorn")
    _refused(["server", "start", "--host", host], 2, "bind host")


@pytest.mark.parametrize("host", ["", "  ", NOT_UTF8])
def test_serve_refuses_an_empty_or_unusable_host(host: str) -> None:
    # An empty host binds every interface.
    pytest.importorskip("uvicorn")
    _refused(
        ["serve", "--experimental", "--no-browser", "--insecure", "--host", host],
        2,
        "bind host",
    )
    assert not _paths.serve_token_path().exists()


def test_serve_refuses_an_empty_capsule_dir() -> None:
    pytest.importorskip("uvicorn")
    _refused(["serve", "--experimental", "--no-browser", "--capsule-dir", ""], 2, "--capsule-dir")


@pytest.mark.parametrize("content", [GARBAGE, b"one\ntwo\n", "caf\u00e9\n".encode()])
def test_server_does_not_use_a_stored_token_no_header_can_carry(content: bytes) -> None:
    from novafabric._token_env import UnusableTokenError
    from novafabric.server.local_token import ensure_local_token, generate_token

    _paths.server_token_path().write_bytes(content)
    for read in (generate_token, ensure_local_token):
        with pytest.raises(UnusableTokenError):
            read()
    assert _paths.server_token_path().read_bytes() == content


@pytest.mark.parametrize("content", [GARBAGE, b"one\ntwo\n", "caf\u00e9\n".encode()])
def test_serve_refuses_a_stored_token_no_header_can_carry(content: bytes) -> None:
    from novafabric._token_env import UnusableTokenError
    from novafabric.serve.auth import generate_token

    _paths.serve_token_path().write_bytes(content)
    with pytest.raises(UnusableTokenError) as caught:
        generate_token()
    assert str(_paths.serve_token_path()) in str(caught.value)


def test_server_preflight_fails_a_stored_token_no_header_can_carry() -> None:
    pytest.importorskip("uvicorn")
    _paths.server_token_path().write_bytes(GARBAGE)
    result = runner.invoke(app, ["doctor", "--check-server"])
    assert result.exit_code == 1, result.output
    assert "cannot carry" in " ".join(result.output.split()), result.output


@pytest.mark.parametrize("dsn", ["not-a-dsn secretpart", NOT_UTF8])
def test_server_start_refuses_a_dsn_libpq_cannot_read(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("psycopg")
    monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", dsn)
    output = _refused(
        ["server", "start", "--backend", "postgres"], 2, "NOVAFABRIC_POSTGRES_DSN"
    )
    assert "secretpart" not in output


@pytest.mark.parametrize(
    "args",
    [
        ["server", "issue-token", "--subject", ""],
        ["server", "issue-token", "--subject", "  "],
        ["server", "issue-token", "--subject", NOT_UTF8],
        ["server", "issue-token", "--subject", "a", "--roles", ""],
        ["server", "issue-token", "--subject", "a", "--roles", NOT_UTF8],
        ["server", "assign-role", "", "reader"],
        ["server", "assign-role", NOT_UTF8, "reader"],
        ["server", "api-key", "create", "--owner", ""],
        ["server", "api-key", "create", "--owner", NOT_UTF8],
        ["server", "scim-map-group", "", "reader", "--config", "s.yaml"],
        ["server", "scim-map-group", NOT_UTF8, "reader", "--config", "s.yaml"],
    ],
)
def test_no_credential_or_role_for_an_empty_or_unreadable_name(
    args: list[str], tmp_path: Path
) -> None:
    pytest.importorskip("uvicorn")
    _refused(args, 2)
    assert not (tmp_path / "s.yaml").exists()
    assert not list((tmp_path / "home").rglob("*.pem"))
    assert not list((tmp_path / "home").rglob("*.db"))


@pytest.mark.parametrize(
    "args",
    [
        ["server", "revoke-role", NOT_UTF8, "reader"],
        ["server", "api-key", "revoke", NOT_UTF8],
        ["server", "api-key", "rotate", NOT_UTF8],
        ["server", "flush-jwks-cache", "--server", NOT_UTF8],
    ],
)
def test_an_argument_that_is_not_utf8_is_named(args: list[str]) -> None:
    pytest.importorskip("uvicorn")
    _refused(args, 2, "not valid UTF-8")


def test_scim_map_group_can_still_remove_an_empty_name(tmp_path: Path) -> None:
    # An earlier version could write one.
    pytest.importorskip("uvicorn")
    (tmp_path / "s.yaml").write_text("scim:\n  group_role_map:\n    '': reader\n")
    result = runner.invoke(
        app, ["server", "scim-map-group", "", "--remove", "--config", "s.yaml"]
    )
    assert result.exit_code == 0, result.output
    assert "reader" not in (tmp_path / "s.yaml").read_text()


@pytest.mark.parametrize("option", ["--from", "--to"])
def test_usage_export_does_not_read_an_empty_period_as_unset(option: str) -> None:
    pytest.importorskip("uvicorn")
    _refused(["server", "usage", "export", option, ""], 2)


def test_events_tail_does_not_read_an_empty_since_as_unset(tmp_path: Path) -> None:
    (tmp_path / "e.jsonl").write_text('{"type": "capsule.created"}\n')
    _refused(["events", "tail", "--log", "e.jsonl", "--since", ""], 2, "--since")


def test_capture_refuses_an_empty_session_id_before_the_workload(tmp_path: Path) -> None:
    _refused(["capture", "--session-id", "", "--", "touch", "ran"], 2, "--session-id")
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--target", NOT_UTF8),
        ("--target-label", NOT_UTF8),
        ("--metric", NOT_UTF8),
        ("--dataset-name", NOT_UTF8),
        ("--dataset-name", ""),
        ("--dataset-version", NOT_UTF8),
        ("--dataset-version", ""),
    ],
)
def test_experiment_run_refuses_unusable_text_before_any_item(
    option: str, value: str, tmp_path: Path
) -> None:
    (tmp_path / "d.jsonl").write_text('{"item_id": "1", "input": "a", "expected": "a"}\n')
    args = ["experiment", "run", "--dataset", "d.jsonl", "--target", "a@1", option, value]
    _refused([*args, "--", "touch", "ran"], 2, option)
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--subject", ""),
        ("--subject", NOT_UTF8),
        ("--subject", "a..b"),
        ("--kuzu-path", ""),
        ("--nats-url", ""),
    ],
)
def test_lineage_consume_refuses_bad_input_before_connecting(option: str, value: str) -> None:
    _refused(["lineage", "consume", "--nats-url", "nats://127.0.0.1:1", option, value], 2, option)


def test_doctor_recover_refuses_an_empty_capsule_store() -> None:
    _refused(["doctor", "--recover", "--capsules", ""], 2, "--capsules")


def test_a_junk_louvain_resolution_variable_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.serve.app import create_app

    monkeypatch.setenv("NOVA_TOPOLOGY_LOUVAIN_RESOLUTION", "junk")
    with caplog.at_level(logging.WARNING):
        create_app(token="x" * 32, capsule_dir=tmp_path, topology_enabled=True)
    assert "NOVA_TOPOLOGY_LOUVAIN_RESOLUTION" in caplog.text
