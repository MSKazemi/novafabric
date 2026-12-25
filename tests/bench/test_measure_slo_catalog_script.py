"""``scripts/measure_slo_catalog.py`` covers the catalog and never passes with a value missing.

Nothing is measured here: the steps are replaced, and the plan, the verdict and the seal log that
one step prepares are checked.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_slo_catalog.py"


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_slo_catalog", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "measure_slo_catalog", module)  # its dataclass needs it
    spec.loader.exec_module(module)
    return module


def _ready(script: ModuleType, monkeypatch: pytest.MonkeyPatch, broken: str = "") -> list[str]:
    """A quiet machine of type "box" whose steps all give 1.0, except the runs named *broken*."""
    ran: list[str] = []

    def run_step(name: str, trial: bool, dsn: str | None, stem: Path) -> str | None:
        ran.append(f"trial:{name}" if trial else stem.name)
        if ran[-1] == broken:
            return "exit 1"
        units = {e: v["unit"] for e, v in script.measured_entries().items()}
        rows = [script.row(i, 1.0, units.get(i, "s"), r2=0.99) for i in script.STEPS[name].gives]
        stem.with_suffix(".json").write_text(json.dumps({"rows": rows}))
        return None

    monkeypatch.setattr(script, "run_step", run_step)
    monkeypatch.setattr(script, "problems_before_start", lambda steps, dsn: [])
    monkeypatch.setattr(script, "machine_facts", lambda declared, out: {"machine": "box"})
    monkeypatch.setattr(script, "tool_versions", lambda steps, dsn: {})
    monkeypatch.setattr(script, "wait_until_quiet", lambda: 0.0)
    return ran


def _main(script: ModuleType, out: Path, *more: str) -> int:
    return script.main(["--out", str(out), "--require-machine", "box", *more])


def test_every_measured_entry_has_a_step(script: ModuleType) -> None:
    assert script.measured_entries()
    assert script.entries_without_a_step() == []


def test_a_full_run_is_complete(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ready(script, monkeypatch)
    assert _main(script, tmp_path / "out") == 0
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["complete"] is True and summary["missing"] == []
    assert set(script.measured_entries()) <= set(summary["values"])
    once = sum(step.once for step in script.STEPS.values())
    assert len([r for r in ran if not r.startswith("trial:")]) == 3 * len(script.STEPS) - 2 * once


def test_one_failed_repeat_makes_the_run_incomplete(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ready(script, monkeypatch, broken="policy-2")
    assert _main(script, tmp_path / "out") == 1
    assert "MISSING policy.decision.p99: 2 of 3 repeats" in capsys.readouterr().out


def test_a_step_left_out_makes_the_run_incomplete(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ready(script, monkeypatch)
    assert _main(script, tmp_path / "out", "--only", "query") == 1
    out = capsys.readouterr().out
    assert "MISSING capture.absolute-overhead.mean: 0 of 3 repeats" in out
    assert "INCOMPLETE" in out


def test_a_step_that_fails_in_the_trial_stops_before_measuring(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ready(script, monkeypatch, broken="trial:rls")
    assert _main(script, tmp_path / "out") == 2
    assert all(r.startswith("trial:") for r in ran)
    assert not (tmp_path / "out" / "summary.json").exists()


def test_another_machine_is_refused(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ready(script, monkeypatch)
    assert script.main(["--out", str(tmp_path / "out"), "--require-machine", "other"]) == 2
    assert ran == []


def test_results_of_two_runs_do_not_mix(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _ready(script, monkeypatch)
    (tmp_path / "summary.json").write_text("{}")
    assert _main(script, tmp_path) == 2
    assert ran == []


def test_missing_tools_are_named_before_the_start(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script.shutil, "which", lambda name: None)
    problems = " ".join(script.problems_before_start(list(script.STEPS), None))
    assert "opa is not on PATH" in problems and "--dsn is needed" in problems


def test_a_cost_that_is_not_linear_is_marked(script: ModuleType, tmp_path: Path) -> None:
    for n in (1, 2, 3):
        rows = [
            script.row("topology.recluster.per-node", 0.01, "s/node", r2=0.99 if n < 3 else 0.6),
            script.row("topology.cluster-load.p99", 0.001 * n, "s"),
        ]
        (tmp_path / f"topology-{n}.json").write_text(json.dumps({"rows": rows}))
    values, _ = script.summarize(tmp_path, 3)
    assert "R2 0.600" in values["topology.recluster.per-node"]["warning"]
    assert values["topology.cluster-load.p99"]["value"] == pytest.approx(0.003)


@pytest.mark.parametrize("args", [[], ["--repeats", "1", "--require-machine", "box"]])
def test_a_measurement_needs_a_machine_and_repeats(
    script: ModuleType, tmp_path: Path, args: list[str]
) -> None:
    with pytest.raises(SystemExit):
        script.main(["--out", str(tmp_path), *args])


def _summary(script: ModuleType, **changed: list[float]) -> dict:
    """Repeats of 1.0 for every value; *changed* replaces those of an id (``_`` for ``.``)."""
    catalog, values = script.measured_entries(), {}
    for step in script.STEPS.values():
        for name, how in step.gives.items():
            key = name.replace(".", "_").replace("-", "_").replace("/", "__")
            repeats = changed.get(key, [1.0, 1.0, 1.0])
            entry = catalog.get(name)
            values[name] = {"value": script.STATISTICS[how](repeats), "repeats": repeats,
                            "unit": entry["unit"] if entry else "s"}
            if entry:
                values[name]["catalog_value"] = entry["value"]
    return {"values": values, "missing": []}


def _verdict(script: ModuleType, summary: dict, name: str) -> dict:
    return next(v for v in script.judge(summary) if v["id"] == name)


def test_every_measured_entry_is_judged(script: ModuleType) -> None:
    judged = {v["id"] for v in script.judge(_summary(script))}
    assert set(script.measured_entries()) <= judged
    given = {name for step in script.STEPS.values() for name in step.gives if "/" not in name}
    assert judged == given


def test_a_worse_value_is_published_as_measured(script: ModuleType) -> None:
    summary = _summary(
        script, policy_decision_p99=[0.5, 0.5, 0.5], lineage_bulk_copy_throughput=[9e4, 9e4, 9e4])
    slow = _verdict(script, summary, "policy.decision.p99")
    assert (slow["verdict"], slow["value"], slow["worse"]) == ("PUBLISH", 0.5, True)
    fast = _verdict(script, summary, "lineage.bulk-copy.throughput")
    assert (fast["verdict"], fast["worse"]) == ("PUBLISH", False)


def test_a_spread_over_the_limit_is_not_published(script: ModuleType) -> None:
    summary = _summary(
        script, diff_engine_100k_calls=[10.0, 10.0, 11.6],
        metadata_rls_overhead_p50=[2.0, 4.0, 7.1])
    for name in ("diff.engine.100k-calls", "metadata.rls-overhead.p50"):
        verdict = _verdict(script, summary, name)
        assert verdict["verdict"] == "NOISY" and "value" not in verdict
    summary = _summary(script, diff_engine_100k_calls=[10.0, 10.0, 11.4])
    assert _verdict(script, summary, "diff.engine.100k-calls")["value"] == 11.4


def test_a_capture_cost_that_depends_on_the_order_is_not_published(script: ModuleType) -> None:
    name = "capture.absolute-overhead.mean"
    summary = _summary(script, capture_absolute_overhead_mean__descending=[1.2])
    assert _verdict(script, summary, name)["verdict"] == "NOISY"
    del summary["values"][f"{name}/descending"]
    assert _verdict(script, summary, name)["verdict"] == "NOISY"


def test_a_missing_repeat_or_a_curve_is_not_published(script: ModuleType) -> None:
    summary = _summary(script)
    summary["missing"] = ["policy.decision.p99: 2 of 3 repeats"]
    summary["values"]["topology.recluster.per-node"]["warning"] = "R2 0.600"
    assert _verdict(script, summary, "policy.decision.p99")["verdict"] == "MISSING"
    assert _verdict(script, summary, "topology.recluster.per-node")["verdict"] == "NOT-LINEAR"
    assert script.print_verdicts(script.judge(summary)) == 1


@pytest.mark.parametrize(("value", "unit", "text"), [
    (4.56, "s", 4.56), (0.029341, "s", 0.0294), (1340.1, "edges/s", 1340.0), (5.199, "x", 5.19),
])
def test_rounding_never_flatters(script: ModuleType, value: float, unit: str, text: float) -> None:
    assert script.published(value, unit) == text


def _log_content(path: Path) -> list[list[tuple]]:
    conn = sqlite3.connect(path)
    try:
        return [
            conn.execute(sql).fetchall()
            for sql in (
                "SELECT leaf_index, leaf_hash, entry_json FROM leaves ORDER BY leaf_index",
                "SELECT tree_size, root_hash, root_version FROM tree_heads ORDER BY tree_size",
                "SELECT key, value FROM log_meta ORDER BY key",
                "SELECT type, name, sql FROM sqlite_master ORDER BY name",
            )
        ]
    finally:
        conn.close()


def test_the_loaded_seal_log_is_the_one_that_appends_leave(
    script: ModuleType, tmp_path: Path
) -> None:
    from novafabric.trust.novaseal.merkle import MerkleLog

    entries = [json.dumps({"i": i}, separators=(",", ":")) for i in range(37)]
    script._fill_sqlite(tmp_path / "loaded.db", entries)
    log = MerkleLog(tmp_path / "appended.db", root_version=2)
    for entry in entries:
        log.append(json.loads(entry))
    log.close()
    loaded = _log_content(tmp_path / "loaded.db")
    assert len(loaded[0]) == len(loaded[1]) == 37
    assert loaded == _log_content(tmp_path / "appended.db")


def test_changing_a_leaf_changes_only_that_leaf(script: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "log.db"
    script._fill_sqlite(path, [json.dumps({"i": i}, separators=(",", ":")) for i in range(9)])
    before = _log_content(path)
    script._change_sqlite(path, 4)
    after = _log_content(path)
    assert [i for i in range(9) if before[0][i] != after[0][i]] == [4]
    assert before[1:] == after[1:]  # the guards are back, so only the leaf explains a failure


def test_loaded_rows_that_appends_would_not_leave_are_refused(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = script._log_rows

    def wrong(entries: list[str]) -> tuple[list, list]:
        leaves, heads = real(entries)
        leaves[3] = (3, "0" * 64, leaves[3][2])
        return leaves, heads

    monkeypatch.setattr(script, "_log_rows", wrong)
    with pytest.raises(script.StepError, match="not one that appends leave"):
        script._fill_sqlite(tmp_path / "log.db", ['{"i":%d}' % i for i in range(9)])
