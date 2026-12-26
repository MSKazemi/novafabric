"""Damaged config, token, key and request input: one refusal, no traceback, nothing changed."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)


def _refused(result: Result, code: int) -> str:
    """The output of a command that stopped itself with *code*, on one line."""
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == code, result.output
    assert "Traceback" not in result.output
    return " ".join(result.output.split())


# ── nova init ────────────────────────────────────────────────────────────────


def _initialised_home() -> Path:
    assert runner.invoke(app, ["init"]).exit_code == 0
    return Path(os.environ["NOVAFABRIC_HOME"])


@pytest.mark.parametrize(
    "key_path", ['"\\0"', '"~no-such-user-for-this-test/key.pem"', "[1]", "5"]
)
def test_init_force_keeps_the_key_when_the_seal_config_names_no_usable_path(key_path: str) -> None:
    root = _initialised_home()
    key = root / "keys" / "signing_key.pem"
    before = key.read_bytes()
    (root / "novaseal.yaml").write_text(f"key_path: {key_path}\n", encoding="utf-8")

    output = _refused(runner.invoke(app, ["init", "--force"]), 1)

    assert "key_path" in output and "Nothing was changed" in output
    assert key.read_bytes() == before
    assert not (root / "keys" / "archive").exists()


@pytest.mark.parametrize("content", [b"\xff\xfe", b"- a\n", b"a: [1,\n"])
def test_init_does_not_call_a_damaged_seal_config_configured(content: bytes) -> None:
    root = _initialised_home()
    (root / "novaseal.yaml").write_bytes(content)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == 0, result.output  # the keypair itself is fine
    output = " ".join(result.output.split())
    assert "Capsule sealing: configured" not in output
    assert "novaseal.yaml" in output and "will not be sealed" in output


# ── nova server, reading server.yaml ─────────────────────────────────────────

_SERVER_COMMANDS = (
    ["server", "saml-metadata"],
    ["server", "scim-map-group", "--list"],
    ["server", "scim-map-group", "Engineering", "writer"],
    ["server", "scim-map-group", "Engineering", "--remove"],
)


def _default_config(content: str) -> Path:
    from novafabric.server.config import default_config_path

    path = default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.mark.parametrize("argv", _SERVER_COMMANDS)
@pytest.mark.parametrize("content", ["- a\n- b\n", "42\n", "[]\n"])
def test_a_default_server_config_that_is_not_a_mapping_is_refused(
    argv: list[str], content: str
) -> None:
    path = _default_config(content)

    output = _refused(runner.invoke(app, argv), 2)

    assert "must be a YAML mapping" in output
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("argv", _SERVER_COMMANDS)
@pytest.mark.parametrize(
    "content",
    [
        "scim: 5\n",
        "scim: []\n",
        "scim:\n  group_role_map: [1]\n",
        "scim:\n  group_role_map: 0\n",
    ],
)
def test_a_wrongly_typed_scim_block_is_refused_and_not_rewritten(
    argv: list[str], content: str
) -> None:
    path = _default_config(content)

    output = _refused(runner.invoke(app, argv), 2)

    assert "scim" in output
    assert path.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("argv", _SERVER_COMMANDS[:2])
def test_a_wrongly_typed_server_section_names_the_key_and_not_the_value(
    argv: list[str],
) -> None:
    _default_config("tls: a-value-that-could-be-secret\n")

    output = _refused(runner.invoke(app, argv), 2)

    assert "tls" in output
    assert "a-value-that-could-be-secret" not in output


# ── nova serve token file ────────────────────────────────────────────────────


def _serve_token_file(monkeypatch: pytest.MonkeyPatch) -> Path:
    from novafabric._paths import serve_token_path

    monkeypatch.delenv("NOVAFABRIC_SERVE_TOKEN", raising=False)
    path = serve_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_a_serve_token_file_that_is_a_directory_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric._token_env import UnusableTokenError
    from novafabric.serve.auth import generate_token

    path = _serve_token_file(monkeypatch)
    path.mkdir()

    with pytest.raises(UnusableTokenError, match="cannot be read") as caught:
        generate_token()

    assert str(path) in str(caught.value)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads any file"
)
def test_a_serve_token_file_without_read_permission_is_not_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric._token_env import UnusableTokenError
    from novafabric.serve.auth import generate_token

    path = _serve_token_file(monkeypatch)
    path.write_text("pinned-token\n", encoding="utf-8")
    path.chmod(0)
    try:
        with pytest.raises(UnusableTokenError, match="cannot be read"):
            generate_token()
    finally:
        path.chmod(0o600)


# ── nova api-proxy ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("POST", "/v1/chat/completions", {"X-Note": "private-\xff"}),
        ("GET", "/v1/models", {"X-Note": "private-\xff"}),
        ("POST", "/v1/a\x01b", {}),
        ("GET", "/v1/a\x7fb", {}),
    ],
)
def test_a_request_that_cannot_be_forwarded_is_answered_502(
    tmp_path: Path, method: str, path: str, headers: dict[str, str]
) -> None:
    from novafabric.cli._proxy_capsule import proxy_writer
    from novafabric.proxy.api_proxy import ApiProxy

    writer = proxy_writer(tmp_path / "cap")
    writer.open()
    proxy = ApiProxy(
        listen_host="127.0.0.1",
        listen_port=1,
        upstream_url="http://127.0.0.1:1",
        writer=writer,
        parent_span_id="0" * 16,
    )

    status, body, _content_type = proxy.serve_one_request_for_test(
        method=method, path=path, headers=headers, body=b"{}"
    )

    assert status == 502
    assert b"private" not in body
    records = (tmp_path / "cap" / "model-calls.jsonl").read_text(encoding="utf-8")
    assert len(records.splitlines()) == (1 if method == "POST" else 0)
    assert "private" not in records


# ── nova events tail ─────────────────────────────────────────────────────────


def test_events_tail_refuses_a_device() -> None:
    # /dev/null, not /dev/zero: before the check, the latter filled the memory.
    output = _refused(runner.invoke(app, ["events", "tail", "--log", os.devnull]), 1)

    assert "not a file" in output


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_events_tail_still_reads_a_pipe(tmp_path: Path) -> None:
    pipe = tmp_path / "events.pipe"
    os.mkfifo(pipe)
    record = b'{"type": "capsule.created", "occurred_at": "2026-01-01T00:00:00Z"}\n'
    feeder = threading.Thread(target=pipe.write_bytes, args=(record,), daemon=True)
    feeder.start()

    result = runner.invoke(app, ["events", "tail", "--log", str(pipe), "--json"])

    feeder.join(timeout=10)
    assert result.exit_code == 0, result.output
    assert "capsule.created" in result.output
