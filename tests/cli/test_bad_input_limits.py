"""A limit that is no limit is refused, or replaced by the default with a warning."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from novafabric.cli.main import app


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.chdir(tmp_path)


REFUSED = [
    (["restore", "set.tar.gz", "--sample", "-1"], "--sample"),
    (["export-blob", "--dest", "out", "--worm", "--worm-retention-days", "0"], "--worm-ret"),
    (["export-blob", "--dest", "out", "--worm", "--worm-retention-days", "-5"], "--worm-ret"),
    (["export-blob", "--dest", "out", "--worm-retention-days", "99999999999"], "--worm-ret"),
    (["list", "--stale", "--stale-days", "-1"], "--stale-days"),
    (["list", "--stale", "--stale-days", "99999999999"], "--stale-days"),
    (["insights", "--top", "-1"], "--top"),
    (["lineage", "metrics", "--top", "-1"], "--top"),
    (["kg", "detect", "run", "--top", "-1"], "--top"),
    (["assure-impact", "report", "--corpus", "c.json", "--worst", "-1"], "--worst"),
    (["daemon", "start", "--max-concurrency", "0"], "--max-concurrency"),
    (["diagnose", "run", "--search-root-cause", "--max-interventions", "0"], "--max-inter"),
    (["cost", "report", "--since-days", "-1"], "--since-days"),
    (["diff", "a", "b", "--hamming", "65"], "--hamming"),
    (["ledger", "verify", "run", "--observed-epoch", "-1"], "--observed-epoch"),
    (["ledger", "anchor", "run", "--epoch", "-1"], "--epoch"),
    (["server", "api-key", "rotate", "k", "--overlap-seconds", "-1"], "--overlap-seconds"),
    (["lineage", "provenance", "r", "--depth", "0"], "--depth"),
    (["lineage", "blast-radius", "r", "--depth", "999999999999"], "--depth"),
    (["lineage", "root-cause", "r", "--depth", "-1"], "--depth"),
    (["lineage", "export-graph", "--ref", "r", "--depth", "0"], "--depth"),
    (["lineage", "consume", "--batch-size", "999999999999"], "--batch-size"),
    (["lineage", "consume", "--fetch-timeout", "1e300"], "--fetch-timeout"),
    (["audit-log", "tail", "--poll-interval", "1e300"], "--poll-interval"),
    (["api-proxy", "--upstream-timeout", "1e300"], "--upstream-timeout"),
    # nan passes a min=, and no comparison with it is ever true.
    (["audit", "coverage", "--threshold", "nan"], "--threshold"),
    (["audit-log", "tail", "--poll-interval", "nan"], "--poll-interval"),
    (["lineage", "consume", "--flush-interval-s", "inf"], "--flush-interval-s"),
    (["suggest-register", "run", "--min-confidence", "nan"], "--min-confidence"),
]


@pytest.mark.parametrize(("args", "option"), REFUSED, ids=[" ".join(a) for a, _ in REFUSED])
def test_the_option_is_refused_and_named(tmp_path: Path, args: list[str], option: str) -> None:
    result = CliRunner().invoke(app, args, env={"COLUMNS": "200"})
    assert result.exit_code == 2, (result.output, result.exception)
    assert isinstance(result.exception, SystemExit)
    assert f"Invalid value for '{option}" in result.output, result.output
    assert not (tmp_path / "nf").exists()


def test_every_decimal_option_of_every_command_refuses_nan_and_inf() -> None:
    """Called directly: a required argument must not hide an unguarded option."""
    seen = 0

    def walk(command: Any) -> None:
        nonlocal seen
        for child in getattr(command, "commands", {}).values():
            walk(child)
        annotations = getattr(command.callback, "__annotations__", {})
        for name, annotation in annotations.items():
            if "float" not in str(annotation):
                continue
            seen += 1
            for value in (math.nan, math.inf, -math.inf):
                with pytest.raises(typer.BadParameter, match="must be a finite number"):
                    command.callback(**{name: value})

    walk(typer.main.get_command(app))
    assert seen > 30


@pytest.mark.parametrize("args", [["--top", "3"], ["--top", "0"], []])
def test_a_usable_limit_still_works(args: list[str]) -> None:
    result = CliRunner().invoke(app, ["lineage", "metrics", *args])
    assert result.exit_code == 0, (result.output, result.exception)


@pytest.mark.parametrize(
    ("raw", "kept"), [("-5", 288), ("0", 288), ("many", 288), ("1.5", 288), ("", 288), ("7", 7)]
)
def test_the_snapshot_limit_is_never_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str, kept: int
) -> None:
    from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

    monkeypatch.setenv("TV5_MAX_FINE_SNAPSHOTS", raw)
    assert SnapshotStore3D(tmp_path / "snaps")._max_fine == kept


@pytest.mark.parametrize(
    ("raw", "window"),
    [("nan", 300.0), ("inf", 300.0), ("-1", 300.0), ("x", 300.0), ("0", 0.0), ("60", 60.0)],
)
def test_the_alert_dedup_window_is_never_dropped(raw: str, window: float) -> None:
    from novafabric.events.alerts import ENV_DEDUP_WINDOW_S, load_alerts_config_from_env

    assert load_alerts_config_from_env({ENV_DEDUP_WINDOW_S: raw}).dedup_window_s == window


@pytest.mark.parametrize("raw", ["nan", "inf", "-1", "0", "soon", "1e300"])
def test_the_duplicate_window_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("NOVA_NATS_DUPLICATE_WINDOW_S", raw)
    result = CliRunner().invoke(app, ["lineage", "consume", "--kuzu-path", "kg/lineage.kuzu"])
    assert result.exit_code == 2, (result.output, result.exception)
    assert f"error: NOVA_NATS_DUPLICATE_WINDOW_S='{raw}'" in result.output
    assert not (tmp_path / "kg").exists()


@pytest.mark.parametrize("value", ["inf", "nan"])
@pytest.mark.parametrize(
    "variable",
    [
        "NOVAFABRIC_SERVER_WEBHOOKS_TIMEOUT_S",
        "NOVAFABRIC_SERVER_USAGE_FLUSH_INTERVAL_S",
        "NOVAFABRIC_SERVER_INGEST_ZIP_MAX_RATIO",
    ],
)
def test_a_server_limit_must_be_finite(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    from novafabric.server.config import ServerConfig

    monkeypatch.setenv(variable, "5")
    ServerConfig()
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError, match="finite number"):
        ServerConfig()
