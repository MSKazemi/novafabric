"""Bad input to the long-running and setup commands: a clear refusal, never exit 0."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _no_listener(*args: object, **kwargs: object) -> int:
    raise AssertionError("the command started a server on bad input")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)
    # A regression must fail the test, not leave a listener running.
    monkeypatch.setattr("novafabric.proxy.api_proxy.ApiProxy.run", _no_listener)
    try:
        import uvicorn
    except ImportError:
        return
    monkeypatch.setattr(uvicorn, "run", _no_listener)


def _file(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def _refused(args: list[str], code: int, *words: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == code, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    for word in words:
        assert word in result.output


def test_events_tail_refuses_a_file_with_no_event_record(tmp_path: Path) -> None:
    log = _file(tmp_path, "events.jsonl", b"\xff\xfe\x00garbage\n")
    _refused(["events", "tail", "--log", log], 1, "no line of")


def test_events_tail_still_skips_one_torn_line(tmp_path: Path) -> None:
    log = _file(tmp_path, "events.jsonl", b'{"type": "capsule.created"}\n{"ty')
    result = runner.invoke(app, ["events", "tail", "--log", log])
    assert result.exit_code == 0, result.output
    assert "capsule.created" in result.output


@pytest.mark.parametrize("args", [["init", "--home", ""], ["capture", "-o", "", "--", "true"]])
def test_an_empty_directory_option_is_not_the_current_directory(
    args: list[str], tmp_path: Path
) -> None:
    _refused(args, 2, "must not be empty")
    assert not (tmp_path / "keys").exists()


def test_init_reports_a_damaged_signing_key(tmp_path: Path) -> None:
    home = str(tmp_path / "nf")
    assert runner.invoke(app, ["init", "--home", home]).exit_code == 0
    assert runner.invoke(app, ["init", "--home", home]).exit_code == 0
    (tmp_path / "nf" / "keys" / "signing_key.pem").write_bytes(b"\xff\xfe")
    _refused(["init", "--home", home], 1, "cannot be read")
    assert runner.invoke(app, ["init", "--home", home, "--force"]).exit_code == 0


@pytest.mark.parametrize(
    "option",
    [["--db-path", "x"], ["--backend", "x"], ["--capsules", "x"], ["--server-config", "x"]],
)
def test_doctor_refuses_an_option_no_check_reads(option: list[str]) -> None:
    _refused(["doctor", *option], 2, "is only read by")


def test_doctor_recover_refuses_a_missing_capsule_store(tmp_path: Path) -> None:
    _refused(["doctor", "--recover", "--capsules", str(tmp_path / "nope")], 2, "not a directory")
    empty = tmp_path / "capsules"
    empty.mkdir()
    assert runner.invoke(app, ["doctor", "--recover", "--capsules", str(empty)]).exit_code == 0


def test_support_bundle_refuses_a_negative_log_window(tmp_path: Path) -> None:
    out = tmp_path / "b.tar.gz"
    _refused(["support-bundle", "--log-window-hours", "-1", "-o", str(out)], 2)
    assert not out.exists()


@pytest.mark.parametrize(
    ("data", "word"),
    [(b"", "holds no tables"), (b"\xff\xfegarbage", "cannot be read"), (None, "not a file")],
)
def test_migrate_dry_run_refuses_a_source_that_is_not_a_registry(
    data: bytes | None, word: str, tmp_path: Path
) -> None:
    source = str(tmp_path) if data is None else _file(tmp_path, "registry.db", data)
    _refused(["migrate-to-postgres", "--source", source, "--dry-run"], 2, word)


def test_collector_rebuild_refuses_a_file_target(tmp_path: Path) -> None:
    target = _file(tmp_path, "out", b"")
    _refused(["collector", "rebuild", "--target", target], 2, "not a directory")


def test_collector_rebuild_reports_an_unreachable_broker(tmp_path: Path) -> None:
    pytest.importorskip("nats")
    _refused(
        ["collector", "rebuild", "--target", str(tmp_path / "out"),
         "--nats-url", "nats://127.0.0.1:1"],
        1,
        "broker unreachable",
    )


def test_lineage_consume_reports_a_broker_failure_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.lineage.consumer import LineageConsumer

    async def _refuse(self: LineageConsumer, **kwargs: object) -> None:
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(LineageConsumer, "run_from_nats", _refuse)
    args = ["lineage", "consume", "--kuzu-path", str(tmp_path / "k")]
    _refused(args, 1, "lineage consume failed")
    _refused([*args, "--batch-size", "0"], 2)


@pytest.mark.parametrize(
    "extra",
    [["--target", ""], ["--target", "a@1", "--timeout", "-1"],
     ["--target", "a@1", "--runs-dir", "items.jsonl"]],
)
def test_experiment_run_refuses_bad_input(extra: list[str], tmp_path: Path) -> None:
    _file(tmp_path, "items.jsonl", b'{"item_id": "a", "input": "x"}\n')
    _refused(["experiment", "run", "--dataset", "items.jsonl", *extra, "--", "true"], 2)


@pytest.mark.parametrize(
    "extra",
    [["--capsule-dir", "afile"], ["--upstream-timeout", "-1"]],
)
def test_api_proxy_refuses_bad_input_before_listening(
    extra: list[str], tmp_path: Path
) -> None:
    _file(tmp_path, "afile", b"")
    _refused(["api-proxy", "--upstream-url", "http://127.0.0.1:1", *extra], 2)


def test_mcp_proxy_refuses_an_upstream_url_without_listen() -> None:
    _refused(["mcp-proxy", "--upstream-url", "http://127.0.0.1:1", "--", "true"], 2, "--listen")


@pytest.mark.parametrize(
    "extra",
    [["--port", "-1"], ["--port", "99999"], ["--capsule-dir", "afile"], ["--db-path", "."]],
)
def test_serve_refuses_bad_input_before_listening(extra: list[str], tmp_path: Path) -> None:
    _file(tmp_path, "afile", b"")
    _refused(["serve", "--experimental", "--no-browser", *extra], 2)


@pytest.mark.parametrize(
    ("extra", "word"),
    [
        (["--host", ""], "bind host is empty"),
        (["--backend", "nonsense"], "unknown backend"),
        (["--log-format", "xml"], "unknown --log-format"),
        (["--port", "99999"], ""),
    ],
)
def test_server_start_refuses_bad_input(extra: list[str], word: str) -> None:
    pytest.importorskip("uvicorn")
    _refused(["server", "start", *extra], 2, word)


def test_server_start_refuses_a_damaged_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pytest.importorskip("uvicorn")
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", _file(tmp_path, "r.db", b"\xff\xfe\x00garbage"))
    _refused(["server", "start"], 2, "not a SQLite database")


@pytest.mark.parametrize(
    "args",
    [
        ["kg", "alias", "list", "x", "--alias-db"],
        ["kg", "alias", "register", "x", "y", "--type", "model", "--alias-db"],
        ["kg", "entity-queue", "list", "--queue-db"],
        ["kg", "entity-queue", "approve", "x", "--canonical", "y", "--queue-db"],
        ["kg", "entity-queue", "reject", "x", "--queue-db"],
        ["kg", "entity-queue", "stats", "--queue-db"],
        ["seal", "verify", "x", "--db"],
        ["seal", "log", "verify", "--db"],
    ],
    ids=" ".join,
)
def test_a_file_that_is_not_a_database_is_refused_and_kept(
    args: list[str], tmp_path: Path
) -> None:
    data = b"\xff\xfe\x00garbage\n"
    db = _file(tmp_path, "bad.db", data)
    _refused([*args, db], 2, "not a")
    assert Path(db).read_bytes() == data


@pytest.mark.parametrize("data", [b"", b'{"a": [', b"\xff\xfe\x00garbage\n"])
def test_mcp_conformance_does_not_pass_a_damaged_vector(data: bytes, tmp_path: Path) -> None:
    (tmp_path / "vectors").mkdir()
    _file(tmp_path / "vectors", "v.json", data)
    _refused(["mcp", "conformance", str(tmp_path / "vectors")], 1, "v.json")
    _refused(["mcp", "conformance", str(tmp_path / "nope")], 2)


def test_a_name_that_is_not_there_is_refused(tmp_path: Path) -> None:
    _refused(["jobs", "cancel", "nope"], 1, "no jobs database")
    _refused(["annotate", "queue", "populate", "nope"], 1, "no annotation queue")
    _refused(["run", "show", str(tmp_path / "nope")], 1, "Not a directory")
    _refused(["model", "chain", "show", "--capsule", str(tmp_path / "nope")], 2, "No capsule")
    _refused(["inspect", "nope"], 1, "not found")
    _refused(["dashboard", "apply", str(tmp_path / "nope")], 1, "nothing was written")
    _refused(["annotate", "next", "--queue", "nope"], 1, "no annotation queue")
    _refused(["memory", "trace", str(tmp_path / "nope"), "--key", "k"], 2, "not a capsule")
