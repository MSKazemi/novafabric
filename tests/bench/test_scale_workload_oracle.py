"""The seeded synthetic workload and its oracle (``scripts/scale_workload.py``, #260).

A small workload (4 runs) is generated once per module through the public
``@agent`` / ``record`` API into a temporary home. The clean tree must verify;
every tampered copy -- a flipped byte, a forgery that also rewrites
``evidence_digests``, a deleted or duplicated capsule, a lineage-store edge
removed, a forged or dropped model-call record, payload bytes injected into a
capsule, the registry database or the audit log, a broken seal -- must make
the oracle fail, so a broken proof can never report PASS. The same workload is
also read back through the ``nova`` CLI (``nova validate``, ``nova lineage
provenance``, ``nova verify --json``), and a second generation from the same
seed must give the same content digest. CI-sized: no network (model calls are
answered by ``httpx.MockTransport``), no Docker, a few seconds.

A larger workload is opt-in: set ``NOVA_SCALE_WORKLOAD_RUNS=<n>`` (CI does not).
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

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
    mp.setenv("NOVAFABRIC_URL_REGISTRY", str(wl.write_url_registry(home)))
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVA_CAPTURE_LEVEL",
        "NOVAFABRIC_SEAL_CONFIG",
        "NOVAFABRIC_CAPTURE_WIRE_RESPONSES",
    ):
        mp.delenv(name, raising=False)


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Generated]:
    out = tmp_path_factory.mktemp("workload")
    plan = wl.build_plan(SPEC)
    assert {r.fails for r in plan.runs} == {True, False}, "test seed must mix outcomes"
    assert {bool(r.model_calls) for r in plan.runs} == {True, False}, "and model-call counts"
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


def _run_with_model_calls(g: Generated) -> int:
    return next(r.index for r in g.plan.runs if r.model_calls)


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


def test_model_calls_use_their_own_random_stream() -> None:
    """Adding model calls changed no other planned value of a seed (only the digest)."""
    with_models = wl.build_plan(SPEC)
    without = wl.build_plan(replace(SPEC, max_model_calls=0))
    assert all(not r.model_calls for r in without.runs)
    assert [replace(r, model_calls=()) for r in with_models.runs] == list(without.runs)
    assert with_models.digest != without.digest


def test_model_call_bodies_are_exact_and_carry_no_payload_marker() -> None:
    call = wl.ModelCallPlan(step=1, response_size=512)
    request = wl.model_request_body(3, call)
    response = wl.model_response_body(3, call)
    assert json.loads(request)["model"] == wl.MODEL_NAME
    assert json.loads(response)["choices"][0]["message"]["content"].startswith(
        "wl-answer-00003-01-"
    )
    assert wl.PAYLOAD_MARKER.encode() not in request + response
    assert wl.model_request_body(3, call) == request  # deterministic bytes


def test_oracle_request_digest_agrees_with_the_wire_codec() -> None:
    """The oracle's own definition of the wire request digest and capture's must agree."""
    from novafabric.capture.hooks._wire_body import request_key

    for run in wl.build_plan(SPEC).runs:
        for call in run.model_calls:
            body = wl.model_request_body(run.index, call)
            assert (
                wl.expected_request_digest(body)
                == request_key("POST", wl.MODEL_URL, body)["digest"]
            )


def test_url_registry_classifies_only_the_synthetic_host(tmp_path: Path) -> None:
    from novafabric.capture.hooks._url_registry import load_url_registry

    registry = load_url_registry(_override_path=wl.write_url_registry(tmp_path))
    assert registry.is_known(wl.MODEL_URL)
    assert registry.gen_ai_system(wl.MODEL_URL) == wl.MODEL_SYSTEM
    assert not registry.is_known("http://model.workload.invalid.example/v1/chat/completions")
    assert not registry.is_known("https://api.openai.com/v1/chat/completions")


def test_file_scan_finds_a_needle_across_a_chunk_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wl, "_SCAN_CHUNK", 4)
    path = tmp_path / "f"
    path.write_bytes(b"abc" + wl.PAYLOAD_MARKER.encode() + b"def")
    assert wl._file_contains(path, wl.PAYLOAD_MARKER.encode())
    path.write_bytes(b"abc" + wl.PAYLOAD_MARKER[:-1].encode() + b"def")
    assert not wl._file_contains(path, wl.PAYLOAD_MARKER.encode())


def test_file_scan_refuses_a_file_over_its_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wl, "MAX_SCAN_FILE_BYTES", 8)
    path = tmp_path / "big"
    path.write_bytes(b"x" * 9)
    with pytest.raises(wl.WorkloadError, match="scan bound"):
        wl._file_contains(path, b"needle")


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
    for key in (
        "missing",
        "partial",
        "duplicate",
        "tampered",
        "payload_leaks",
        "home_payload_leaks",
        "sealed",
        # The CLI read-back is opt-in on verify(); off, it counts nothing.
        "cli_validated",
        "cli_lineage_matched",
        "cli_seal_verified",
        "not_verified",
    ):
        assert c[key] == 0, key
    # The home scan is not vacuous: it read the registry database.
    assert c["home_files_scanned"] >= 1
    assert (generated.out / "home" / "registry.db").is_file()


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


def test_model_calls_are_recorded_from_the_mock_endpoint(generated: Generated) -> None:
    index = _run_with_model_calls(generated)
    run = generated.plan.runs[index]
    cap = _capsule(generated, index)
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    assert manifest["model_call_count"] == len(run.model_calls)
    records = [json.loads(line) for line in (cap / "model-calls.jsonl").read_text().splitlines()]
    assert len(records) == len(run.model_calls)
    for record, call in zip(records, run.model_calls, strict=True):
        assert record["endpoint"] == wl.MODEL_URL
        assert record["gen_ai.system"] == wl.MODEL_SYSTEM
        response = record["extensions"]["io.novafabric.wire.response"]
        assert response["status"] == 200
        assert "".join(response["chunks"]).encode() == wl.model_response_body(index, call)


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
    assert {"git_dirty", "memory_bytes"} <= report["harness"].keys()
    assert report["timing"]["samples"] == len(generated.plan.runs)
    assert report["capture"] == {"level": "standard", "sealed": False}
    assert report["public_surfaces"] == {"checked": False, "commands": []}
    assert report["timing"]["oracle_s"] is None
    assert report["oracle_stopped_reason"] is None
    assert report["limits"]["max_oracle_seconds"] == wl.Limits().max_oracle_seconds
    assert "not a threshold" in report["timing"]["method"]
    assert report["not_run"] == 0
    json.dumps(report)  # serialisable as written


@pytest.mark.parametrize("sealed", [False, True])
def test_report_lists_what_the_run_did_not_cover(generated: Generated, sealed: bool) -> None:
    """A PASS must not read as covering a dimension the harness never generated."""
    report = wl.build_report(
        generated.plan,
        generated.gen,
        _verify(generated),
        limits=wl.Limits(),
        command=[],
        sealed=sealed,
    )
    ids = [item["id"] for item in report["not_covered"]]
    assert {"tenants", "server_mode", "rejected_count", "capacity"} <= set(ids)
    assert ("sealing" in ids) is not sealed
    assert len(ids) == len(set(ids))
    assert all(item["reason"] for item in report["not_covered"])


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


def _forge_model_calls(cap: Path, edit: Any) -> None:
    path = cap / "model-calls.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps(r) + "\n" for r in edit(records)))
    _rebind(cap, "model-calls.jsonl")


def test_forged_model_call_response_fails(generated: Generated, tmp_path: Path) -> None:
    """A rebound edit to a recorded response body is caught by its planned digest."""
    g = _clone(generated, tmp_path / "t")

    def edit(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        records[0]["extensions"]["io.novafabric.wire.response"]["chunks"] = ["{}"]
        return records

    _forge_model_calls(_capsule(g, _run_with_model_calls(g)), edit)
    result = _verify(g)
    assert result.counts["tampered"] == 0
    assert result.expected_digest != result.observed_digest
    _assert_fails(result, "model_calls")


def test_dropped_model_call_record_fails(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    _forge_model_calls(_capsule(g, _run_with_model_calls(g)), lambda records: records[1:])
    _assert_fails(_verify(g), "model_calls")


def test_payload_bytes_in_the_registry_database_are_caught(
    generated: Generated, tmp_path: Path
) -> None:
    g = _clone(generated, tmp_path / "t")
    con = sqlite3.connect(g.db)
    with con:
        con.execute(
            "INSERT INTO lineage_nodes (node_id, kind, ref, first_seen_capsule_run_id, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            ("leak", "asset", "leak", None, json.dumps({"p": wl.PAYLOAD_MARKER + "x"})),
        )
    con.close()
    result = _verify(g)
    assert result.counts["home_payload_leaks"] == 1
    assert result.counts["verified"] == len(g.plan.runs)  # the capsules themselves are clean
    _assert_fails(result, "payload_home")


def test_payload_bytes_in_the_audit_log_are_caught(generated: Generated, tmp_path: Path) -> None:
    g = _clone(generated, tmp_path / "t")
    with (g.out / "home" / "audit.jsonl").open("a") as fh:
        fh.write(json.dumps({"event": "x", "detail": wl.PAYLOAD_MARKER + "00000"}) + "\n")
    result = _verify(g)
    assert result.counts["home_payload_leaks"] == 1
    _assert_fails(result, "payload_home")


def test_home_scan_without_the_registry_database_fails(
    generated: Generated, tmp_path: Path
) -> None:
    """A scan that never saw the registry database must not pass as clean."""
    g = _clone(generated, tmp_path / "t")
    for path in (g.out / "home").glob("registry.db*"):
        path.unlink()
    result = wl.verify(g.plan, g.out, g.gen.executed, db_path=tmp_path / "elsewhere.db")
    _assert_fails(result, "home_scan")


def test_unscannable_home_file_fails_closed(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "t")
    (g.out / "home" / "audit.jsonl").write_bytes(b"x" * 64)
    real = wl._file_contains

    def bounded(path: Path, needle: bytes) -> bool:
        if path.name == "audit.jsonl":
            raise wl.WorkloadError("larger than the scan bound")
        return real(path, needle)

    monkeypatch.setattr(wl, "_file_contains", bounded)
    _assert_fails(_verify(g), "home_scan")


def test_unsealed_capsules_fail_a_sealed_verification(generated: Generated) -> None:
    result = wl.verify(
        generated.plan, generated.out, generated.gen.executed, db_path=generated.db, sealed=True
    )
    assert result.counts["sealed"] == 0
    _assert_fails(result, "seal")


# ---------------------------------------------------------------- bounds


def test_model_calls_without_a_classifying_registry_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _env(monkeypatch, tmp_path / "home")
    empty = tmp_path / "empty-registry.yaml"
    empty.write_text('schema_version: "0.1.0"\npatterns: []\n')
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(empty))
    with pytest.raises(wl.WorkloadError, match="URL registry"):
        wl.generate(wl.build_plan(SPEC), tmp_path)
    assert not (tmp_path / "capsules").exists()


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


# ------------------------------------------------- public surfaces (nova CLI)


def _verify_public(g: Generated, *, sealed: bool = False) -> Any:
    return wl.verify(
        g.plan, g.out, g.gen.executed, db_path=g.db, sealed=sealed, public_surfaces=True
    )


def test_public_surfaces_agree_with_the_clean_workload(generated: Generated) -> None:
    """``nova validate`` and ``nova lineage provenance`` read every capsule back."""
    result = _verify_public(generated)
    n = len(generated.plan.runs)
    assert result.failures == []
    assert result.ok
    assert result.counts["cli_validated"] == n
    assert result.counts["cli_lineage_matched"] == n
    assert result.counts["cli_seal_verified"] == 0  # unsealed: nova verify is not run
    assert result.counts["verified"] == n
    # The CLI wrote nothing payload-bearing under the home it was pointed at.
    assert result.counts["home_payload_leaks"] == 0


def test_cli_lineage_reads_the_store_and_catches_a_missing_edge(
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
    result = _verify_public(g)
    assert result.counts["cli_lineage_matched"] == len(g.plan.runs) - 1
    assert any(f["check"] == "cli_lineage" and f["run"] == 0 for f in result.failures)
    _assert_fails(result, "cli_lineage")


def test_cli_validate_catches_a_partial_record(generated: Generated, tmp_path: Path) -> None:
    """A stream cut short mid-record (rebound, so the digest check passes) fails
    ``nova validate`` and the oracle's own stream check, and never crashes it."""
    g = _clone(generated, tmp_path / "t")
    index = _success_run_with_files(g)
    cap = _capsule(g, index)
    with (cap / "tool-calls.jsonl").open("a") as fh:
        fh.write('{"tool_name": "synthetic_to')
    _rebind(cap, "tool-calls.jsonl")
    result = _verify_public(g)
    assert result.counts["tampered"] == 0
    assert result.counts["cli_validated"] == len(g.plan.runs) - 1
    failed = {f["check"] for f in result.failures if f["run"] == index}
    assert {"cli_validate", "jsonl"} <= failed, result.failures
    # The partial last line is reported once, not again as invalid JSON.
    jsonl = [f for f in result.failures if f["run"] == index and f["check"] == "jsonl"]
    assert len(jsonl) == 1, jsonl
    _assert_fails(result, "cli_validate")


def test_a_line_that_is_not_a_json_object_fails_the_oracle(
    generated: Generated, tmp_path: Path
) -> None:
    g = _clone(generated, tmp_path / "t")
    cap = _capsule(g, 0)
    with (cap / "lineage.jsonl").open("a") as fh:
        fh.write("[1, 2, 3]\n")
    _rebind(cap, "lineage.jsonl")
    result = _verify(g)
    assert any(f["check"] == "jsonl" and f["run"] == 0 for f in result.failures)
    _assert_fails(result, "jsonl")


def test_jsonl_lines_split_on_newline_only(tmp_path: Path) -> None:
    """U+2028 and U+0085 are legal inside a JSON string; they must not split a record."""
    cap = tmp_path / "cap"
    cap.mkdir()
    record = {"edge_type": "consumed", "note": "a\u2028b\u0085c"}
    (cap / "lineage.jsonl").write_text(
        json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    assert wl._jsonl_errors(cap) == []
    assert wl._read_jsonl(cap / "lineage.jsonl") == [record]


def test_oracle_budget_leaves_runs_not_verified_and_never_passes(
    generated: Generated,
) -> None:
    """A spent oracle budget is INCOMPLETE: the unchecked runs are counted, not passed."""
    n = len(generated.plan.runs)
    result = wl.verify(
        generated.plan, generated.out, generated.gen.executed, db_path=generated.db, max_seconds=0
    )
    assert result.counts["not_verified"] == n
    assert result.counts["generated"] == result.counts["verified"] == 0
    assert result.stopped_reason is not None and "oracle time budget" in result.stopped_reason
    assert result.counts["home_files_scanned"] >= 1  # the home scan still ran
    report = wl.build_report(generated.plan, generated.gen, result, limits=wl.Limits(), command=[])
    assert report["verdict"] == "INCOMPLETE"
    assert report["oracle_stopped_reason"] == result.stopped_reason


def test_cli_crash_is_reported_not_raised(generated: Generated, tmp_path: Path) -> None:
    """A command that raises (not exits) is a failure with the exception named."""
    import click

    cli = wl._NovaCli(generated.out / "home", generated.db)

    def boom() -> None:
        raise RuntimeError("synthetic crash")

    cli._command = click.Command(
        "nova",
        callback=boom,
        context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    )
    code, _out, crash = cli("validate", str(tmp_path))
    assert code != 0
    assert crash == "RuntimeError"


def test_same_seed_regenerates_the_same_content(generated: Generated, tmp_path: Path) -> None:
    """Reproducibility: a second generation of the same spec in a fresh home has
    the same plan and the same content digest, though its run ids differ (the
    capsules are content-identical, not byte-identical)."""
    out = tmp_path / "again"
    plan = wl.build_plan(SPEC)
    with pytest.MonkeyPatch.context() as mp:
        _env(mp, out / "home")
        gen = wl.generate(plan, out)
    again = Generated(plan=plan, out=out, gen=gen)
    first, second = _verify(generated), _verify(again)
    assert second.ok, second.failures
    assert plan.digest == generated.plan.digest
    assert second.observed_digest == first.observed_digest == first.expected_digest
    assert {_capsule(again, i).name for i in gen.executed}.isdisjoint(
        {_capsule(generated, i).name for i in generated.gen.executed}
    )


# ------------------------------------------------------------------- CLI


def _cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``main`` isolates by writing os.environ; register every key so teardown restores it."""
    _env(monkeypatch, tmp_path / "unused-home")  # NOVAFABRIC_URL_REGISTRY included
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")  # recorded, so undo removes it
    monkeypatch.delenv("NOVAFABRIC_DB_PATH")


def test_cli_writes_a_passing_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    code = wl.main(["--out", str(out), "--runs", "2", "--seed", "11", "--failure-rate", "0"])
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code == 0, report["failures"]
    assert report["verdict"] == "PASS"
    assert report["counts"]["verified"] == 2
    # The command line always reads every capsule back through the nova CLI.
    assert report["public_surfaces"] == {
        "checked": True,
        "commands": ["nova validate", "nova lineage provenance"],
    }
    assert report["counts"]["cli_validated"] == 2
    assert report["counts"]["cli_lineage_matched"] == 2
    assert "tenants" in {item["id"] for item in report["not_covered"]}
    assert "not covered: " in capsys.readouterr().out
    assert isinstance(report["timing"]["oracle_s"], float)
    assert (out / "home" / "registry.db").is_file()  # lineage indexed inside --out
    # The report names no local path: the --out value is redacted.
    assert str(tmp_path) not in json.dumps(report)
    assert report["command"][1:3] == ["--out", "<out>"]


def test_cli_oracle_budget_exits_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    code = wl.main(
        ["--out", str(out), "--runs", "1", "--failure-rate", "0", "--max-oracle-seconds", "0"]
    )
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code == 3
    assert report["verdict"] == "INCOMPLETE"
    assert report["counts"]["not_verified"] == 1
    assert report["stopped_reason"] is None  # generation finished; the oracle stopped
    assert "oracle time budget" in report["oracle_stopped_reason"]
    assert report["limits"]["max_oracle_seconds"] == 0


def test_cli_seal_signs_every_capsule_and_the_oracle_checks_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--seal``: a throwaway local identity in the isolated home, every seal verified."""
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    code = wl.main(["--out", str(out), "--runs", "2", "--seed", "11", "--seal"])
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code == 0, report["failures"]
    assert report["capture"] == {"level": "standard", "sealed": True}
    assert report["counts"]["sealed"] == 2
    assert report["counts"]["cli_seal_verified"] == 2  # nova verify --json agrees
    assert "nova verify --json" in report["public_surfaces"]["commands"]
    assert (out / "home" / "novaseal.yaml").is_file()  # the key stayed inside --out
    assert (out / "home" / "keys").is_dir()

    # A consistent forgery (bytes changed, evidence_digests rebound) passes the
    # digest check but not the seal, which signed the original manifest.
    plan = wl.build_plan(wl.WorkloadSpec(seed=11, runs=2))
    (cap,) = [p for p in (out / "capsules" / "run-00000").iterdir() if p.is_dir()]
    with (cap / "trace.jsonl").open("a") as fh:
        fh.write(json.dumps({"forged": True}) + "\n")
    _rebind(cap, "trace.jsonl")
    result = wl.verify(plan, out, [0, 1], sealed=True, public_surfaces=True)
    assert result.counts["tampered"] == 0
    assert result.counts["sealed"] == 1
    assert any(f["check"] == "seal" and f["run"] == 0 for f in result.failures)
    # nova verify refuses it too: the seal no longer binds the capsule.
    assert result.counts["cli_seal_verified"] == 1
    assert any(f["check"] == "cli_verify" and f["run"] == 0 for f in result.failures)
    assert not result.ok


def test_oracle_seal_check_rejects_a_bad_or_foreign_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oracle's own DSSE check, with no help from ``nova verify``."""
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    assert wl.main(["--out", str(out), "--runs", "1", "--seed", "11", "--seal"]) == 0
    (cap,) = [p for p in (out / "capsules" / "run-00000").iterdir() if p.is_dir()]
    cert = out / "home" / "keys" / "novaseal" / "signing.crt.pem"
    assert wl._seal_error(cap, cert) is None

    dsse = cap / ".seal" / "manifest.dsse"
    original = dsse.read_bytes()
    envelope = json.loads(original)
    signature = bytearray(base64.b64decode(envelope["signatures"][0]["sig"]))
    signature[-1] ^= 1
    envelope["signatures"][0]["sig"] = base64.b64encode(bytes(signature)).decode()
    dsse.write_text(json.dumps(envelope))
    assert "does not verify" in str(wl._seal_error(cap, cert))

    # Signed by somebody else: a valid signature, but not under the trusted key.
    envelope = json.loads(original)
    payload = base64.b64decode(envelope["payload"])
    kind = envelope["payloadType"].encode()
    pae = b"DSSEv1 %d %b %d %b" % (len(kind), kind, len(payload), payload)
    stranger = ec.generate_private_key(ec.SECP256R1())
    envelope["signatures"][0]["sig"] = base64.b64encode(
        stranger.sign(pae, ec.ECDSA(hashes.SHA256()))
    ).decode()
    dsse.write_text(json.dumps(envelope))
    assert "does not verify" in str(wl._seal_error(cap, cert))

    dsse.write_bytes(original)
    with (cap / "trace.jsonl").open("a") as fh:
        fh.write("{}\n")
    assert "digest mismatch: trace.jsonl" in str(wl._seal_error(cap, cert))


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


# --------------------------------------------------------- opt-in larger size

_LARGE_RUNS = os.environ.get("NOVA_SCALE_WORKLOAD_RUNS", "")


@pytest.mark.skipif(
    not _LARGE_RUNS.isdigit(),
    reason="larger workload is opt-in: set NOVA_SCALE_WORKLOAD_RUNS=<runs> (CI does not)",
)
def test_opt_in_larger_workload_verifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same harness at a size you choose, sealed so ``nova verify`` is read back
    too; still bounded by the spec limits."""
    _cli_env(monkeypatch, tmp_path)
    runs = int(_LARGE_RUNS)
    out = tmp_path / "wl"
    code = wl.main(
        [
            "--out", str(out), "--runs", str(runs), "--seal",
            "--max-seconds", "1800", "--max-oracle-seconds", "1800",
        ]
    )  # fmt: skip
    if not 1 <= runs <= wl.HARD_MAX_RUNS:
        assert code == 2  # out of bounds: refused before anything is written
        return
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code in (0, 3), report["failures"]  # 3: a budget stopped it, what ran verified
    assert report["failures_total"] == 0
    executed = runs - report["not_run"]
    assert report["counts"]["not_verified"] == 0
    for key in ("verified", "sealed", "cli_validated", "cli_lineage_matched", "cli_seal_verified"):
        assert report["counts"][key] == executed, key


# ------------------------------------------------- API read-back (experimental)


def test_api_readback_matches_the_clean_tree(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    summary, failures = wl.api_readback(g.plan, g.out, g.gen.executed)
    assert failures == []
    assert summary["status"] == "experimental"
    assert summary["expected"] == summary["listed"] == summary["total_reported"] == len(
        g.gen.executed
    )
    assert summary["ids_matched"] is True
    assert summary["status_matched"] == len(g.gen.executed)
    assert summary["detail_ok"] == summary["detail_checked"] == len(g.gen.executed)
    assert isinstance(summary["list_s"], float)


def test_api_readback_catches_a_deleted_capsule(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    shutil.rmtree(_capsule(g, g.gen.executed[0]))
    summary, failures = wl.api_readback(g.plan, g.out, g.gen.executed)
    assert summary["ids_matched"] is False
    assert "api_expected" in {f["check"] for f in failures}


def test_api_readback_catches_a_forged_status(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    manifest_path = _capsule(g, g.gen.executed[0]) / "capsule.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["status"] = "not-a-planned-status"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=True))
    summary, failures = wl.api_readback(g.plan, g.out, g.gen.executed)
    assert summary["ids_matched"] is False
    assert "api_status" in {f["check"] for f in failures}


def test_api_readback_stops_on_its_time_budget(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    summary, failures = wl.api_readback(g.plan, g.out, g.gen.executed, max_seconds=0.0)
    assert failures == []  # a spent budget is not a mismatch ...
    assert summary["stopped_reason"]  # ... but it is named, and never reported as matched
    assert summary["ids_matched"] is False


def test_parse_sweep_sizes() -> None:
    assert wl.parse_sweep_sizes("10, 100,1000") == [10, 100, 1000]
    for bad in ("", "a,b", "0", "10001", ",".join(["1"] * 9)):
        with pytest.raises(wl.WorkloadError):
            wl.parse_sweep_sizes(bad)


def test_cli_default_run_has_no_api_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    assert wl.main(["--out", str(out), "--runs", "2", "--seed", "11", "--failure-rate", "0"]) == 0
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert "api_readback" not in report
    assert "ingest_sweep" not in report
    assert "dashboard_api" in {item["id"] for item in report["not_covered"]}
    assert not (out / "api-readback").exists()


def test_cli_api_readback_and_sweep_report_only_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    code = wl.main(
        [
            "--out", str(out), "--runs", "2", "--seed", "11", "--failure-rate", "0",
            "--api-readback", "--ingest-sweep", "1,2",
        ]
    )  # fmt: skip
    report = json.loads((out / wl.REPORT_NAME).read_text())
    assert code == 0, report["failures"]
    assert report["verdict"] == "PASS"
    assert report["api_readback"]["ids_matched"] is True
    assert report["api_readback"]["expected"] == 2
    assert "dashboard_api" not in {item["id"] for item in report["not_covered"]}
    rows = report["ingest_sweep"]["sizes"]
    assert [r["runs"] for r in rows] == [1, 2]
    assert all(r["generated"] == r["runs"] and r["api_ids_matched"] for r in rows)
    assert all(isinstance(r["ingest_s"], float) for r in rows)
    assert report["ingest_sweep"]["status"] == "experimental"


def test_cli_rejects_a_bad_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _cli_env(monkeypatch, tmp_path)
    out = tmp_path / "wl"
    assert wl.main(["--out", str(out), "--runs", "1", "--ingest-sweep", "ten"]) == 2
    assert not (out / wl.REPORT_NAME).exists()


def test_a_read_back_stopped_by_its_budget_is_incomplete_not_pass(generated: Generated) -> None:
    """The sweep and the read-back have their own budget; a stop there checked nothing."""
    done = {"runs": 10, "generated": 10, "stopped_reason": None, "readback_stopped_reason": None}
    assert wl._unfinished_checks({"stopped_reason": None}, [done]) == []
    stopped = [
        wl._unfinished_checks({"stopped_reason": "api read-back time budget reached"}, None),
        wl._unfinished_checks(None, [{**done, "readback_stopped_reason": "budget"}]),
        wl._unfinished_checks(None, [{**done, "generated": 3, "stopped_reason": "budget"}]),
    ]
    assert all(len(found) == 1 for found in stopped), stopped


def test_an_unplanned_capsule_store_fails(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    (g.out / "capsules" / "run-99999").mkdir()
    result = wl.verify(g.plan, g.out, g.gen.executed)
    assert "unexpected" in {f["check"] for f in result.failures}


def test_an_unreadable_manifest_fails_the_run_and_does_not_crash(
    generated: Generated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    g = _clone(generated, tmp_path / "c")
    _env(monkeypatch, g.out / "home")
    (_capsule(g, g.gen.executed[0]) / "capsule.yaml").write_bytes(b"a: [\x00")
    result = wl.verify(g.plan, g.out, g.gen.executed)
    assert result.counts["partial"] == 1
