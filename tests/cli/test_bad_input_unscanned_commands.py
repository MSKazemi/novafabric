"""Missing, empty, damaged and non-UTF-8 input to proxies, capture and setup commands.

``"\\udcff"`` is how Python hands over an argument byte that is not UTF-8, and how it
reads such a byte in a file name.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.proxy.api_proxy import ApiProxy

runner = CliRunner()

NOT_UTF8 = "\udcff"
_API = ["api-proxy", "--upstream-url", "http://127.0.0.1:9"]
_MCP = ["mcp-proxy", "--upstream-url", "http://127.0.0.1:9/mcp"]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    for name in (
        "NOVAFABRIC_SPAN_ID",
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_EXPERIMENTS_DIR",
        "NOVAFABRIC_ENVIRONMENT",
        "NOVAFABRIC_BACKEND",
        "NOVAFABRIC_LOG_DIR",
        "NOVA_EVENTS_LOG",
        "NOVA_NATS_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def _run(*args: str, code: int) -> str:
    """Run ``nova *args*``; no traceback. Returns the output with line wraps removed."""
    result: Result = runner.invoke(app, list(args))
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == code, result.output
    return result.output.replace("\n", "")


# ── proxies ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("command", [_API, _MCP], ids=["api-proxy", "mcp-proxy"])
@pytest.mark.parametrize("host", [NOT_UTF8, "a..b", "  "], ids=["not-utf8", "empty-part", "blank"])
def test_a_proxy_refuses_a_listen_host_that_cannot_be_a_name(
    tmp_path: Path, command: list[str], host: str
) -> None:
    out = _run(*command, "--listen", f"{host}:8765", code=2)
    assert "--listen" in out
    assert not (tmp_path / ".novafabric").exists()  # refused before a capsule is made


@pytest.mark.parametrize("name", ["x[/red]y", "cap" + NOT_UTF8], ids=["markup", "not-utf8"])
def test_api_proxy_starts_with_an_odd_capsule_name(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # A proxy stands between the workload and its model: printing a path must not stop it.
    started: list[bool] = []

    def run(self: ApiProxy) -> int:
        started.append(True)
        return 0

    monkeypatch.setattr(ApiProxy, "run", run)
    _run(*_API, "--capsule-dir", name, code=0)
    assert started == [True]


def test_mcp_proxy_forwards_damaged_and_non_utf8_messages_unchanged() -> None:
    sent = b"\xff\xfe\nnot json\n\n[1]\n"
    result = runner.invoke(app, ["mcp-proxy", "--", "cat"], input=sent)
    assert result.exit_code == 0, (result.output, result.exception)
    assert result.stdout_bytes == sent


# ── capture: the workload runs whatever bytes it is given ────────────────────


@pytest.mark.parametrize(
    "setup",
    ["argument", "environment-variable"],
)
def test_capture_runs_a_workload_with_non_utf8_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: str
) -> None:
    extra: list[str] = []
    if setup == "argument":
        extra = [NOT_UTF8]
    else:
        monkeypatch.setenv("NOVAFABRIC_ENVIRONMENT", "prod" + NOT_UTF8)
    out_dir = tmp_path / "runs"
    command = ["sh", "-c", "touch ran", *extra]
    _run("capture", "--no-daemon", "-o", str(out_dir), "--", *command, code=0)
    assert (tmp_path / "ran").exists()
    (capsule,) = [p for p in out_dir.iterdir() if (p / "capsule.yaml").is_file()]
    _run("validate", str(capsule), code=0)


@pytest.mark.parametrize("option", ["--environment", "--variant-label"])
def test_capture_names_a_non_utf8_tag_before_or_after_recording_it(
    tmp_path: Path, option: str
) -> None:
    # Either the value is refused before the workload starts, or the capsule is whole.
    out_dir = tmp_path / "runs"
    tags = [option, "x" + NOT_UTF8]
    if option == "--variant-label":
        tags += ["--experiment", "e", "--variant", "v", "--variant-source", "s"]
    result = runner.invoke(
        app, ["capture", "-o", str(out_dir), *tags, "--", "touch", "ran"]
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    if (tmp_path / "ran").exists():
        assert result.exit_code == 0, result.output
        (capsule,) = list(out_dir.iterdir())
        _run("validate", str(capsule), code=0)
    else:
        assert result.exit_code == 2, result.output
        assert not out_dir.exists() or not list(out_dir.iterdir())


# ── init, doctor, support-bundle ─────────────────────────────────────────────


def test_init_and_doctor_accept_a_home_with_a_non_utf8_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ("nf" + NOT_UTF8)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    _run("init", code=0)
    assert (home / "capsules").is_dir()
    _run("doctor", code=0)


@pytest.mark.parametrize(
    "kind", ["log-file", "variable", "log-directory"], ids=str
)
def test_support_bundle_is_written_despite_a_non_utf8_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("NOVAFABRIC_LOG_DIR", str(logs))
    if kind == "log-file":
        (logs / f"server{NOT_UTF8}.log").write_text("started\n")
    elif kind == "variable":
        monkeypatch.setenv("NOVA_X" + NOT_UTF8, "1")
    else:
        monkeypatch.setenv("NOVAFABRIC_LOG_DIR", str(tmp_path / ("none" + NOT_UTF8)))
    out = _run("support-bundle", "-o", "bundle.tar.gz", code=0)
    assert "Support bundle written" in out
    assert (tmp_path / "bundle.tar.gz").stat().st_size > 0


@pytest.mark.parametrize("output", ["", "."], ids=["empty", "directory"])
def test_support_bundle_refuses_an_output_that_is_no_file(output: str) -> None:
    out = _run("support-bundle", "-o", output, code=1)
    assert "Error" in out


@pytest.mark.parametrize("option", ["--backend", "--postgres-dsn"])
def test_doctor_refuses_an_empty_storage_option(option: str) -> None:
    out = _run("doctor", "--check-storage", option, "", code=2)
    assert option in out
    assert "must not be empty" in out


# ── events tail, collector rebuild ───────────────────────────────────────────


def test_events_tail_refuses_an_empty_type(tmp_path: Path) -> None:
    (tmp_path / "e.jsonl").write_text('{"type": "capsule.created"}\n')
    out = _run("events", "tail", "--log", "e.jsonl", "--type", "", code=2)
    assert "--type must not be empty" in out


def test_collector_rebuild_refuses_an_empty_broker_url(tmp_path: Path) -> None:
    # "$UNSET" must not fall back to the broker of the environment.
    out = _run("collector", "rebuild", "--target", "out", "--nats-url", "", code=2)
    assert "--nats-url must not be empty" in out
    assert not (tmp_path / "out").exists()


# ── experiment run ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "line", "word"),
    [
        ("items.jsonl", '{"item_id": "a\\ud800", "expected": "1"}\n', ":1:"),
        (f"items{NOT_UTF8}.jsonl", '{"item_id": "a", "expected": "1"}\n', "--dataset-name"),
    ],
    ids=["item-id", "file-name"],
)
def test_experiment_run_refuses_a_name_its_record_cannot_hold(
    tmp_path: Path, name: str, line: str, word: str
) -> None:
    (tmp_path / name).write_text(line)
    out = _run(
        "experiment", "run", "--dataset", name, "--target", "a@1", "--", "touch", "ran", code=2
    )
    assert word in out
    assert not (tmp_path / "ran").exists()


# ── server ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("config", ["", "."], ids=["empty", "directory"])
def test_scim_map_group_refuses_a_config_that_is_no_file(config: str) -> None:
    pytest.importorskip("fastapi")
    out = _run("server", "scim-map-group", "team", "reader", "--config", config, code=2)
    assert "--config" in out


def test_usage_reconcile_refuses_an_empty_capsule_dir() -> None:
    # Path("") is the current directory: --apply would book it as drift.
    pytest.importorskip("fastapi")
    out = _run("server", "usage", "reconcile", "--capsule-dir", "", code=2)
    assert "--capsule-dir" in out


# ── migrate-to-postgres ──────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["x[/red].db", f"x{NOT_UTF8}.db"], ids=["markup", "not-utf8"])
def test_migrate_names_a_missing_source_with_an_odd_name(name: str) -> None:
    out = _run("migrate-to-postgres", "--source", name, "--dry-run", code=2)
    assert "Source database not found" in out


def test_migrate_dry_run_prints_odd_source_and_log_names(tmp_path: Path) -> None:
    import sqlite3

    conn = sqlite3.connect(tmp_path / "r[bold].db")
    conn.execute(
        "CREATE TABLE eval_results "
        "(id TEXT, asset_id TEXT, suite_name TEXT, passed INTEGER, score_json TEXT, run_at TEXT)"
    )
    conn.close()
    log = "l[bold].jsonl"
    out = _run(
        "migrate-to-postgres", "--source", "r[bold].db", "--log", log, "--dry-run", code=0
    )
    assert "r[bold].db" in out
    assert log in out
