"""The seeded synthetic workload and its oracle (``scripts/scale_workload.py``, #260).

A small workload (4 runs) is generated once per module through the public
``@agent`` / ``record`` API into a temporary home. The clean tree must verify;
every tampered copy -- a flipped byte, a forgery that also rewrites
``evidence_digests``, a deleted or duplicated capsule, a lineage-store edge
removed, payload bytes injected -- must make the oracle fail, so a broken proof
can never report PASS. CI-sized: no network, no Docker, a few seconds.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "scale_workload", REPO / "scripts" / "scale_workload.py"
)
assert _spec and _spec.loader
wl = importlib.util.module_from_spec(_spec)
sys.modules["scale_workload"] = wl
_spec.loader.exec_module(wl)

#: Seed 4 at failure_rate 0.5 plans two successful and two failing runs; the
#: fixture asserts the mix rather than trusting this comment.
SPEC = wl.WorkloadSpec(seed=4, runs=4, failure_rate=0.5)


@dataclass
class Generated:
    plan: Any
    out: Path
    gen: Any

    @property
    def db(self) -> Path:
        return self.out / "home" / "registry.db"


def _env(mp: pytest.MonkeyPatch, home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    mp.setenv("NOVAFABRIC_HOME", str(home))
    mp.setenv("NOVAFABRIC_DB_PATH", str(home / "registry.db"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    mp.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    mp.delenv("NOVA_CAPTURE_LEVEL", raising=False)


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Generated]:
    out = tmp_path_factory.mktemp("workload")
    plan = wl.build_plan(SPEC)
    assert {r.fails for r in plan.runs} == {True, False}, "test seed must mix outcomes"
    with pytest.MonkeyPatch.context() as mp:
        _env(mp, out / "home")
        gen = wl.generate(plan, out)
    yield Generated(plan=plan, out=out, gen=gen)


def _clone(src: Generated, dst: Path) -> Generated:
    """A private copy to tamper with; the lineage DB is copied with SQLite's backup API."""
    shutil.copytree(src.out, dst, ignore=shutil.ignore_patterns("registry.db*"))
    with sqlite3.connect(src.db) as a, sqlite3.connect(dst / "home" / "registry.db") as b:
        a.backup(b)
    return Generated(plan=src.plan, out=dst, gen=src.gen)


def _verify(g: Generated) -> Any:
    return wl.verify(g.plan, g.out, g.gen.executed, db_path=g.db)


def _capsule(g: Generated, index: int) -> Path:
    (cap,) = [p for p in (g.out / "capsules" / f"run-{index:05d}").iterdir() if p.is_dir()]
    return cap


def _success_run_with_files(g: Generated) -> int:
    return next(r.index for r in g.plan.runs if not r.fails and r.file_events and r.tools)


def _rebind(cap: Path, rel: str) -> None:
    """Forge consistently: rewrite the manifest digest of *rel* to match its new bytes."""
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    data = (cap / rel).read_bytes()
    manifest["evidence_digests"][rel] = {
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest, sort_keys=True))


# ------------------------------------------------------------------------ plan


def test_same_seed_same_plan_digest_and_a_new_seed_changes_it() -> None:
    assert wl.build_plan(SPEC).digest == wl.build_plan(SPEC).digest
    assert wl.build_plan(SPEC) == wl.build_plan(SPEC)
    assert wl.build_plan(replace(SPEC, seed=5)).digest != wl.build_plan(SPEC).digest


def test_plan_respects_its_spec() -> None:
    spec = wl.WorkloadSpec(seed=1, runs=50, max_tools=5, max_consumed=2, asset_pool=4)
    for run in wl.build_plan(spec).runs:
        assert spec.min_tools <= len(run.tools) <= spec.max_tools
        assert 1 <= len(run.consumed) <= spec.max_consumed
        assert list(run.consumed) == sorted(set(run.consumed))
        assert len(run.file_events) <= spec.max_file_events
        assert all(c.payload_size in spec.payload_sizes for c in run.tools)


@pytest.mark.parametrize(
    "bad",
    [
        {"runs": 0},
        {"runs": wl.HARD_MAX_RUNS + 1},
        {"min_tools": 3, "max_tools": 2},
        {"max_consumed": 7, "asset_pool": 6},
        {"payload_sizes": (8,), "payload_weights": (1,)},
        {"payload_sizes": (64, 128), "payload_weights": (1,)},
        {"failure_rate": 1.5},
    ],
)
def test_out_of_bounds_spec_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(wl.WorkloadError):
        wl.build_plan(replace(SPEC, **bad))


def test_payload_has_its_planned_size_and_marker() -> None:
    call = wl.ToolCall(step=3, payload_size=512)
    payload = wl.payload_for(7, call)
    assert len(payload) == 512
    assert payload.startswith(wl.PAYLOAD_MARKER)


def test_oracle_argument_digest_agrees_with_the_capture_codec() -> None:
    """The oracle's own definition and capture's must agree; drift is a real finding."""
    from novafabric.capture._tool_codec import redacted_arguments_digest

    for run in wl.build_plan(SPEC).runs:
        for call in run.tools:
            args = wl.tool_arguments(run.index, call)
            assert wl.expected_argument_digest(args) == redacted_arguments_digest(args)


# ------------------------------------------------------------------ clean run


def test_clean_workload_verifies_end_to_end(generated: Generated) -> None:
    result = _verify(generated)
    n = len(generated.plan.runs)
    assert result.failures == []
    assert result.ok
    assert result.expected_digest == result.observed_digest
    c = result.counts
    for key in ("generated", "acknowledged", "durable", "indexed", "verified"):
        assert c[key] == n, key
    assert c["failed_as_planned"] == sum(r.fails for r in generated.plan.runs)
    for key in ("missing", "partial", "duplicate", "tampered", "payload_leaks"):
        assert c[key] == 0, key


def test_capsules_are_real_sdk_capsules_with_lineage(generated: Generated) -> None:
    index = _success_run_with_files(generated)
    run = generated.plan.runs[index]
    cap = _capsule(generated, index)
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    assert manifest["capture_mode"] == "sdk-decorator"
    assert manifest["run_id"] == cap.name
    assert manifest["tool_call_count"] == len(run.tools)
    edges = [json.loads(line) for line in (cap / "lineage.jsonl").read_text().splitlines()]
    assert sorted(e["target"]["asset_ref"] for e in edges) == list(run.consumed)


def test_report_is_a_reproducibility_manifest(generated: Generated) -> None:
    result = _verify(generated)
    report = wl.build_report(
        generated.plan, generated.gen, result, limits=wl.Limits(), command=["scale_workload.py"]
    )
    assert report["schema"] == wl.REPORT_SCHEMA
    assert report["verdict"] == "PASS"
    assert report["fixture"]["plan_digest"] == generated.plan.digest
    assert report["fixture"]["seed"] == SPEC.seed
    assert report["harness"]["script_sha256"].startswith("sha256:")
    assert report["timing"]["samples"] == len(generated.plan.runs)
    assert "not a threshold" in report["timing"]["method"]
    assert report["not_run"] == 0
    json.dumps(report)  # serialisable as written


# --------------------------------------------------------- broken proof -> FAIL


def _assert_fails(result: Any, check: str) -> None:
    assert not result.ok
    assert any(f["check"] == check for f in result.failures), result.failures
    report = wl.build_report(
        wl.build_plan(SPEC),
        wl.GenerationResult(executed=[0, 1, 2, 3]),
        result,
        limits=wl.Limits(),
        command=[],
    )
    assert report["verdict"] == "FAIL"


def test_flipped_byte_is_reported_as_tampered(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    index = _success_run_with_files(g)
    path = _capsule(g, index) / "tool-calls.jsonl"
    data = bytearray(path.read_bytes())
    data[10] ^= 0x01
    path.write_bytes(bytes(data))
    result = _verify(g)
    assert result.counts["tampered"] == 1
    assert result.counts["verified"] == len(g.plan.runs) - 1
    _assert_fails(result, "evidence")


def test_forgery_that_rebinds_the_digest_still_fails(generated: Generated, tmp_path: Path) -> None:
    """Rewriting the manifest digest hides the edit from a digest check, not from the plan."""
    g = _clone(generated, tmp_path / "t")
    index = _success_run_with_files(g)
    cap = _capsule(g, index)
    rel = "file_events.jsonl"
    (cap / rel).write_text((cap / rel).read_text().replace("file-00.dat", "file-99.dat"))
    _rebind(cap, rel)
    result = _verify(g)
    assert result.counts["tampered"] == 0
    assert result.expected_digest != result.observed_digest
    _assert_fails(result, "file_events")


def test_unlisted_file_is_reported_as_tampered(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    (_capsule(g, 0) / "planted.txt").write_text("not evidence")
    result = _verify(g)
    assert result.counts["tampered"] == 1
    _assert_fails(result, "evidence")


def test_deleted_capsule_is_reported_missing(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    shutil.rmtree(_capsule(g, 1))
    result = _verify(g)
    assert result.counts["missing"] == 1
    assert result.counts["acknowledged"] == len(g.plan.runs) - 1
    _assert_fails(result, "missing")


def test_duplicated_capsule_is_reported(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    cap = _capsule(g, 2)
    shutil.copytree(cap, cap.with_name(cap.name[:-1] + ("A" if cap.name[-1] != "A" else "B")))
    result = _verify(g)
    assert result.counts["duplicate"] == 1
    _assert_fails(result, "duplicate")


def test_edge_missing_from_the_lineage_store_is_caught(
    generated: Generated, tmp_path: Path
) -> None:
    g = _clone(generated, tmp_path / "t")
    run_id = _capsule(g, 0).name
    with sqlite3.connect(g.db) as con:
        deleted = con.execute(
            "DELETE FROM lineage_edges WHERE rowid IN (SELECT rowid FROM lineage_edges "
            "WHERE capsule_run_id = ? LIMIT 1)",
            (run_id,),
        ).rowcount
    assert deleted == 1
    result = _verify(g)
    assert result.counts["indexed"] == len(g.plan.runs) - 1
    _assert_fails(result, "lineage_store")


def test_payload_bytes_in_a_capsule_are_caught(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    cap = _capsule(g, 0)
    with (cap / "trace.jsonl").open("a") as fh:
        fh.write(json.dumps({"leak": wl.PAYLOAD_MARKER + "00000-00-xxxx"}) + "\n")
    _rebind(cap, "trace.jsonl")
    result = _verify(g)
    assert result.counts["payload_leaks"] == 1
    _assert_fails(result, "payload")


# ---------------------------------------------------------------- bounds


def test_payload_keeping_capture_level_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, tmp_path / "home")
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    with pytest.raises(wl.WorkloadError, match="standard"):
        wl.generate(wl.build_plan(SPEC), tmp_path)
    assert not (tmp_path / "capsules").exists()


def test_time_budget_stops_before_any_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, tmp_path / "home")
    plan = wl.build_plan(SPEC)
    gen = wl.generate(plan, tmp_path, wl.Limits(max_seconds=0))
    assert gen.executed == []
    assert gen.stopped_reason and "time budget" in gen.stopped_reason
    result = wl.verify(plan, tmp_path, gen.executed, db_path=tmp_path / "home" / "registry.db")
    report = wl.build_report(plan, gen, result, limits=wl.Limits(max_seconds=0), command=[])
    assert report["verdict"] == "INCOMPLETE"
    assert report["not_run"] == len(plan.runs)


def test_disk_budget_stops_between_runs_and_what_ran_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, tmp_path / "home")
    plan = wl.build_plan(SPEC)
    gen = wl.generate(plan, tmp_path, wl.Limits(max_bytes=1))
    assert gen.executed == [0]
    assert gen.stopped_reason and "disk budget" in gen.stopped_reason
    result = wl.verify(plan, tmp_path, gen.executed, db_path=tmp_path / "home" / "registry.db")
    assert result.ok and result.counts["verified"] == 1
    report = wl.build_report(plan, gen, result, limits=wl.Limits(max_bytes=1), command=[])
    assert report["verdict"] == "INCOMPLETE"


# ------------------------------------------------------------------- CLI


def _cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``main`` isolates by writing os.environ; register every key so teardown restores it."""
    _env(monkeypatch, tmp_path / "unused-home")
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")  # recorded, so undo removes it
    monkeypatch.delenv("NOVAFABRIC_DB_PATH")


def test_cli_writes_a_passing_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    code = wl.main(["--out", str(out), "--runs", "2", "--seed", "11", "--failure-rate", "0"])
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code == 0, report["failures"]
    assert report["verdict"] == "PASS"
    assert report["counts"]["verified"] == 2
    assert (out / "home" / "registry.db").is_file()  # lineage indexed inside --out
    # The report names no local path: the --out value is redacted.
    assert str(tmp_path) not in json.dumps(report)
    assert report["command"][1:3] == ["--out", "<out>"]


def test_cli_refuses_a_non_empty_out_and_a_bad_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(monkeypatch, tmp_path)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "x").write_text("x")
    assert wl.main(["--out", str(busy)]) == 2
    a_file = tmp_path / "a-file"
    a_file.write_text("x")
    assert wl.main(["--out", str(a_file)]) == 2  # a file, not a directory: no traceback
    assert wl.main(["--out", str(tmp_path / "new"), "--runs", "0"]) == 2
    assert not (tmp_path / "new").exists()


def test_redact_out_replaces_both_spellings() -> None:
    assert wl._redact_out(["--out", "/home/u/x", "--runs", "3"]) == [
        "--out",
        "<out>",
        "--runs",
        "3",
    ]
    assert wl._redact_out(["--out=/home/u/x"]) == ["--out=<out>"]
    assert wl._redact_out(["--runs", "3"]) == ["--runs", "3"]
