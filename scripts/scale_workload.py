#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Seeded synthetic capsule / event / lineage workload and its verification oracle (#260).

Three steps, each usable on its own:

1. :func:`build_plan` turns a :class:`WorkloadSpec` (seed, run count, tool calls
   per run, payload-size distribution, asset-pool lineage topology, failure rate)
   into a pure, deterministic plan. The same spec always gives the same plan and
   the same ``plan_digest`` -- that digest is the fixture identity.
2. :func:`generate` executes the plan through the **public Python API**: every
   planned run is one ``@agent``-decorated call (``novafabric.sdk.agent``) that
   makes ``@record.tool`` calls, emits ``record.file_event`` events and records
   asset consumption with ``record_asset_consumption`` -- so each run is a real
   capsule, finalised (secret scan, ``lineage.jsonl``, lineage index,
   ``evidence_digests``) by the same path every in-process capture uses.
   Generation stops between runs at a disk or wall-clock budget.
3. :func:`verify` is the oracle. It derives every expectation from the plan
   alone, recomputes every digest with :mod:`hashlib`, and checks the system's
   read-back against it: the capsule on disk, its manifest counts and
   ``evidence_digests``, the recorded tool-argument digests, the file events,
   ``lineage.jsonl`` and the lineage store (``LineageStore.all_edges``). It also
   checks that no generated payload byte reached the capsule at the default
   capture level.

Stdlib plus NovaFabric's own dependencies; no network, no Docker, no service.
The defaults are CI-sized (8 runs, well under a minute). Larger
workloads are opt-in through the flags and stay bounded by ``--max-bytes`` and
``--max-seconds``. Timings in the report are informational samples from the
machine that ran it, never a threshold or a capacity claim.

Usage::

    uv run python scripts/scale_workload.py --out /tmp/wl            # 8 runs, seed 260
    uv run python scripts/scale_workload.py --out /tmp/wl --runs 200 --seed 7

Exit codes: 0 PASS, 1 FAIL, 2 usage error, 3 INCOMPLETE (a budget stopped
generation; every run that did execute was still verified).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPORT_SCHEMA = "novafabric.scale-workload.report/v1"
REPORT_NAME = "workload-report.json"
#: Prefix of every generated payload; it must never appear in a capsule at the
#: default capture level (arguments are kept as digests only).
PAYLOAD_MARKER = "NFWL-PAYLOAD-"
TOOL_NAME = "synthetic_tool"
AGENT_NAME = "scale-workload"
AGENT_VERSION = "1"
FAILURE_TYPE = "SyntheticWorkloadError"
ASSET_STATUS = "development"

#: Hard upper bounds for one invocation -- a typo must not fill a disk.
HARD_MAX_RUNS = 10_000
HARD_MAX_TOOLS_PER_RUN = 64
HARD_MAX_FILE_EVENTS_PER_RUN = 64
HARD_MAX_PAYLOAD_BYTES = 1 << 20
HARD_MAX_ASSET_POOL = 10_000
#: Failures listed in the report; the counts stay exact beyond it.
MAX_REPORTED_FAILURES = 50
#: Capture levels that keep tool arguments verbatim (NOVA_CAPTURE_LEVEL).
_PAYLOAD_LEVELS = frozenset({"forensic", "air_gapped"})
_SKIP_DIGEST_TOP = frozenset({"capsule.yaml", ".seal"})


class WorkloadError(Exception):
    """The spec or the environment cannot produce a valid workload."""


# --------------------------------------------------------------------------- spec


@dataclass(frozen=True)
class WorkloadSpec:
    """Parameters of one synthetic workload. Every field feeds ``plan_digest``."""

    seed: int = 260
    runs: int = 8
    min_tools: int = 1
    max_tools: int = 4
    max_file_events: int = 3
    #: Tool-argument payload sizes in bytes and their relative weights.
    payload_sizes: tuple[int, ...] = (32, 512, 4096)
    payload_weights: tuple[int, ...] = (6, 3, 1)
    #: Lineage topology: runs consume 1..max_consumed assets from a shared pool.
    asset_pool: int = 6
    max_consumed: int = 3
    #: Probability that a run raises after emitting its events.
    failure_rate: float = 0.125

    def validate(self) -> None:
        """Raise :class:`WorkloadError` for an out-of-bounds spec."""
        checks: list[tuple[bool, str]] = [
            (1 <= self.runs <= HARD_MAX_RUNS, f"runs must be 1..{HARD_MAX_RUNS}"),
            (
                0 <= self.min_tools <= self.max_tools <= HARD_MAX_TOOLS_PER_RUN,
                f"need 0 <= min_tools <= max_tools <= {HARD_MAX_TOOLS_PER_RUN}",
            ),
            (
                0 <= self.max_file_events <= HARD_MAX_FILE_EVENTS_PER_RUN,
                f"max_file_events must be 0..{HARD_MAX_FILE_EVENTS_PER_RUN}",
            ),
            (
                len(self.payload_sizes) == len(self.payload_weights) > 0,
                "payload_sizes and payload_weights must be non-empty and the same length",
            ),
            (
                all(
                    len(PAYLOAD_MARKER) + 16 <= s <= HARD_MAX_PAYLOAD_BYTES
                    for s in self.payload_sizes
                ),
                f"each payload size must be {len(PAYLOAD_MARKER) + 16}..{HARD_MAX_PAYLOAD_BYTES}",
            ),
            (all(w > 0 for w in self.payload_weights), "payload weights must be positive"),
            (
                1 <= self.asset_pool <= HARD_MAX_ASSET_POOL,
                f"asset_pool must be 1..{HARD_MAX_ASSET_POOL}",
            ),
            (1 <= self.max_consumed <= self.asset_pool, "need 1 <= max_consumed <= asset_pool"),
            (0.0 <= self.failure_rate <= 1.0, "failure_rate must be 0..1"),
        ]
        errors = [msg for ok, msg in checks if not ok]
        if errors:
            raise WorkloadError("; ".join(errors))


@dataclass(frozen=True)
class ToolCall:
    step: int
    payload_size: int


@dataclass(frozen=True)
class FileEventPlan:
    operation: str
    path: str
    size_bytes: int


@dataclass(frozen=True)
class RunPlan:
    index: int
    tools: tuple[ToolCall, ...]
    file_events: tuple[FileEventPlan, ...]
    consumed: tuple[str, ...]
    fails: bool


@dataclass(frozen=True)
class Plan:
    spec: WorkloadSpec
    runs: tuple[RunPlan, ...]

    @property
    def digest(self) -> str:
        """Fixture identity: sha256 over the canonical JSON of the whole plan."""
        return "sha256:" + hashlib.sha256(_canonical(asdict(self)).encode()).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def build_plan(spec: WorkloadSpec) -> Plan:
    """The deterministic plan for *spec*; a pure function of the spec."""
    spec.validate()
    rng = random.Random(spec.seed)
    assets = [f"wl-asset-{j:04d}@v1" for j in range(spec.asset_pool)]
    ops = ("read", "write", "append", "stat")
    runs: list[RunPlan] = []
    for i in range(spec.runs):
        n_tools = rng.randint(spec.min_tools, spec.max_tools)
        tools = tuple(
            ToolCall(step=s, payload_size=rng.choices(spec.payload_sizes, spec.payload_weights)[0])
            for s in range(n_tools)
        )
        n_files = rng.randint(0, spec.max_file_events)
        files = tuple(
            FileEventPlan(
                operation=rng.choice(ops),
                path=f"workload/run-{i:05d}/file-{k:02d}.dat",
                size_bytes=rng.choices(spec.payload_sizes, spec.payload_weights)[0],
            )
            for k in range(n_files)
        )
        consumed = tuple(sorted(rng.sample(assets, rng.randint(1, spec.max_consumed))))
        runs.append(
            RunPlan(
                index=i,
                tools=tools,
                file_events=files,
                consumed=consumed,
                fails=rng.random() < spec.failure_rate,
            )
        )
    return Plan(spec=spec, runs=tuple(runs))


def payload_for(run: int, call: ToolCall) -> str:
    """The tool-argument payload of one planned call (low entropy, exact size)."""
    head = f"{PAYLOAD_MARKER}{run:05d}-{call.step:02d}-"
    return head + "x" * (call.payload_size - len(head))


def tool_arguments(run: int, call: ToolCall) -> dict[str, Any]:
    """The canonical arguments ``synthetic_tool`` binds for one planned call."""
    return {"run": run, "step": call.step, "payload": payload_for(run, call)}


def expected_argument_digest(arguments: dict[str, Any]) -> str:
    """Independent recomputation of the recorded ``io.novafabric.arguments_digest``.

    The documented form (ADR-0300 D6): sha256 over sorted-key compact JSON,
    first 32 hex characters. Written here from that definition, not imported, so
    a change to the capture side shows up as an oracle failure.
    """
    text = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


# --------------------------------------------------------------------- generation


@dataclass(frozen=True)
class Limits:
    """Budgets checked between runs; generation stops cleanly when one is spent."""

    max_bytes: int = 64 << 20
    max_seconds: float = 120.0


@dataclass
class GenerationResult:
    executed: list[int] = field(default_factory=list)
    durations_s: list[float] = field(default_factory=list)
    bytes_written: int = 0
    elapsed_s: float = 0.0
    stopped_reason: str | None = None


class SyntheticWorkloadError(RuntimeError):
    """Raised on purpose by a planned failure run."""


def _run_store(out_dir: Path, index: int) -> Path:
    return out_dir / "capsules" / f"run-{index:05d}"


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total


def _payload_level_active() -> bool:
    return os.environ.get("NOVA_CAPTURE_LEVEL", "standard").strip().lower() in _PAYLOAD_LEVELS


def generate(plan: Plan, out_dir: Path, limits: Limits | None = None) -> GenerationResult:
    """Execute *plan* into ``out_dir/capsules/run-NNNNN/<run_id>/``.

    Refuses a payload-keeping capture level (``forensic``/``air_gapped``): the
    harness promises that payload content never lands in a capsule. The lineage
    index goes wherever the environment points the registry database
    (``NOVAFABRIC_HOME`` / ``NOVAFABRIC_DB_PATH``) -- the CLI isolates both.
    """
    if _payload_level_active():
        raise WorkloadError(
            "NOVA_CAPTURE_LEVEL keeps tool arguments verbatim; run the workload at "
            "the default 'standard' level"
        )
    from novafabric.capture import record
    from novafabric.registry.service import record_asset_consumption
    from novafabric.sdk.agent import agent

    limits = limits or Limits()

    @record.tool(name=TOOL_NAME, mutation_class="read-only")
    def synthetic_tool(run: int, step: int, payload: str) -> dict[str, int]:
        return {"run": run, "step": step, "length": len(payload)}

    result = GenerationResult()
    t_start = time.monotonic()
    for run in plan.runs:
        if result.bytes_written >= limits.max_bytes:
            result.stopped_reason = f"disk budget reached ({limits.max_bytes} bytes)"
            break
        if time.monotonic() - t_start >= limits.max_seconds:
            result.stopped_reason = f"time budget reached ({limits.max_seconds} s)"
            break
        store = _run_store(out_dir, run.index)
        store.mkdir(parents=True, exist_ok=False)

        def body(run: RunPlan = run, store: Path = store) -> None:
            capsules = [p for p in store.iterdir() if p.is_dir()]
            if len(capsules) != 1:
                raise WorkloadError(f"run {run.index}: expected one open capsule, found {capsules}")
            for call in run.tools:
                synthetic_tool(run=run.index, step=call.step, payload=payload_for(run.index, call))
            for fe in run.file_events:
                record.file_event(operation=fe.operation, path=fe.path, size_bytes=fe.size_bytes)
            for asset_ref in run.consumed:
                record_asset_consumption(asset_ref, ASSET_STATUS, capsules[0])
            if run.fails:
                raise SyntheticWorkloadError(f"planned failure of run {run.index}")

        captured = agent(name=AGENT_NAME, version=AGENT_VERSION, capsule_dir=store)(body)
        t0 = time.monotonic()
        try:
            captured()
        except SyntheticWorkloadError:
            pass
        result.durations_s.append(time.monotonic() - t0)
        result.executed.append(run.index)
        result.bytes_written += _tree_bytes(store)
    result.elapsed_s = time.monotonic() - t_start
    return result


# ------------------------------------------------------------------------- oracle


@dataclass
class OracleResult:
    counts: dict[str, int]
    failures: list[dict[str, Any]]
    expected_digest: str
    observed_digest: str

    @property
    def ok(self) -> bool:
        return not self.failures and self.expected_digest == self.observed_digest


def _read_jsonl(path: Path) -> list[dict[str, Any]] | None:
    if not path.is_file() or path.is_symlink():
        return None
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _evidence_files(capsule: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in sorted(capsule.rglob("*")):
        rel = path.relative_to(capsule)
        if rel.parts[0] in _SKIP_DIGEST_TOP or path.is_dir():
            continue
        found[rel.as_posix()] = path
    return found


def _run_identity(
    run: RunPlan,
    *,
    status: str,
    arg_digests: Sequence[str | None],
    file_events: Iterable[tuple[Any, Any, Any]],
    consumed: Iterable[str],
) -> Any:
    """What one run is, independent of run ids and timestamps."""
    return {
        "index": run.index,
        "status": status,
        "arguments": list(arg_digests),
        "file_events": [list(fe) for fe in file_events],
        "consumed": sorted(consumed),
    }


def _store_edges(db_path: Path | None) -> dict[str, list[dict[str, Any]]]:
    from novafabric.lineage._store import LineageStore

    by_run: dict[str, list[dict[str, Any]]] = {}
    for edge in LineageStore(db_path=db_path).all_edges():
        by_run.setdefault(str(edge.get("capsule_run_id")), []).append(edge)
    return by_run


def verify(
    plan: Plan, out_dir: Path, executed: Sequence[int], db_path: Path | None = None
) -> OracleResult:
    """Check every executed run of *plan* under *out_dir* against the plan.

    Counts: ``generated`` (runs executed), ``acknowledged`` (exactly one capsule
    directory), ``durable`` (a parseable ``capsule.yaml`` naming its run and
    carrying ``evidence_digests``), ``indexed`` (the lineage store holds exactly
    the planned edges), ``verified`` (every check passed), ``failed_as_planned``,
    ``missing``, ``partial``, ``duplicate``, ``tampered`` (a byte on disk differs
    from its recorded digest, or a file is unlisted) and ``payload_leaks``.
    """
    import yaml  # NovaFabric runtime dependency; capsule.yaml is YAML

    counts: dict[str, int] = dict.fromkeys(
        (
            "generated",
            "acknowledged",
            "durable",
            "indexed",
            "verified",
            "failed_as_planned",
            "missing",
            "partial",
            "duplicate",
            "tampered",
            "payload_leaks",
        ),
        0,
    )
    failures: list[dict[str, Any]] = []
    expected_ids: list[Any] = []
    observed_ids: list[Any] = []
    edges_by_run = _store_edges(db_path)
    marker = PAYLOAD_MARKER.encode()

    def fail(run: int, check: str, detail: str) -> None:
        failures.append({"run": run, "check": check, "detail": detail[:300]})

    plan_by_index = {r.index: r for r in plan.runs}
    for index in executed:
        run = plan_by_index[index]
        counts["generated"] += 1
        want_status = "failure" if run.fails else "success"
        want_args = [expected_argument_digest(tool_arguments(index, c)) for c in run.tools]
        want_files = [(f.operation, f.path, f.size_bytes) for f in run.file_events]
        expected_ids.append(
            _run_identity(
                run,
                status=want_status,
                arg_digests=want_args,
                file_events=want_files,
                consumed=run.consumed,
            )
        )
        before = len(failures)

        store = _run_store(out_dir, index)
        capsules = sorted(p for p in store.iterdir() if p.is_dir()) if store.is_dir() else []
        if not capsules:
            counts["missing"] += 1
            fail(index, "missing", f"no capsule under {store.relative_to(out_dir)}")
            observed_ids.append(None)
            continue
        if len(capsules) > 1:
            counts["duplicate"] += 1
            fail(index, "duplicate", f"{len(capsules)} capsules for one planned run")
        counts["acknowledged"] += 1
        cap = capsules[0]
        run_id = cap.name

        manifest_path = cap / "capsule.yaml"
        manifest: dict[str, Any] = {}
        if manifest_path.is_file():
            loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            manifest = loaded if isinstance(loaded, dict) else {}
        digests = manifest.get("evidence_digests")
        if manifest.get("run_id") != run_id or not isinstance(digests, dict):
            counts["partial"] += 1
            fail(index, "durable", "capsule.yaml missing, unparseable, or without evidence_digests")
            observed_ids.append(None)
            continue
        counts["durable"] += 1

        # Evidence bytes: recomputed here, compared with what the manifest binds.
        on_disk = _evidence_files(cap)
        tampered = False
        for rel, entry in sorted(digests.items()):
            path = on_disk.get(rel)
            if path is None:
                tampered = True
                fail(index, "evidence", f"{rel} is bound by evidence_digests but absent")
            elif not isinstance(entry, dict) or entry.get("sha256") != _sha256_file(path):
                tampered = True
                fail(index, "evidence", f"{rel} does not match its evidence_digests entry")
        for rel in sorted(set(on_disk) - set(digests)):
            tampered = True
            fail(index, "evidence", f"{rel} is on disk but not bound by evidence_digests")
        if tampered:
            counts["tampered"] += 1

        # Content protection: no payload byte in any capsule file.
        leaked = [rel for rel, p in on_disk.items() if marker in p.read_bytes()]
        if marker in manifest_path.read_bytes():
            leaked.append("capsule.yaml")
        if leaked:
            counts["payload_leaks"] += 1
            fail(index, "payload", f"payload content found in {sorted(leaked)}")

        # Manifest outcome and counts.
        status = str(manifest.get("status"))
        if status != want_status:
            fail(index, "status", f"status {status!r}, planned {want_status!r}")
        if manifest.get("exit_code") != (1 if run.fails else 0):
            fail(index, "exit_code", f"exit_code {manifest.get('exit_code')!r}")
        if run.fails:
            if (manifest.get("error") or {}).get("type") == FAILURE_TYPE:
                counts["failed_as_planned"] += 1
            else:
                fail(index, "error", "planned failure not recorded as such")
        if manifest.get("tool_call_count") != len(run.tools):
            fail(
                index,
                "tool_call_count",
                f"manifest says {manifest.get('tool_call_count')!r}, planned {len(run.tools)}",
            )

        # Tool calls: order, name and the argument digest the oracle recomputes.
        tool_records = _read_jsonl(cap / "tool-calls.jsonl") or []
        got_args = [
            (r.get("extensions") or {}).get("io.novafabric.arguments_digest") for r in tool_records
        ]
        if [r.get("tool_name") for r in tool_records] != [TOOL_NAME] * len(run.tools):
            fail(index, "tool_calls", f"{len(tool_records)} records, planned {len(run.tools)}")
        if got_args != want_args:
            fail(index, "tool_arguments", "recorded argument digests differ from the plan")

        # Extended events.
        file_records = _read_jsonl(cap / "file_events.jsonl") or []
        got_files = [(r.get("operation"), r.get("path"), r.get("size_bytes")) for r in file_records]
        if got_files != want_files:
            fail(index, "file_events", f"{len(got_files)} file events, planned {len(want_files)}")

        # Lineage: the capsule's own lineage.jsonl and the store's read-back.
        def consumed_of(edges: Iterable[dict[str, Any]]) -> list[str]:
            return [
                str((e.get("target") or {}).get("asset_ref"))
                for e in edges
                if e.get("edge_type") == "consumed"
            ]

        capsule_edges = consumed_of(_read_jsonl(cap / "lineage.jsonl") or [])
        if sorted(capsule_edges) != list(run.consumed):
            fail(index, "lineage_capsule", f"lineage.jsonl consumed {sorted(capsule_edges)}")
        store_edges = consumed_of(e["payload"] for e in edges_by_run.get(run_id, []))
        if len(store_edges) != len(set(store_edges)):
            counts["duplicate"] += 1
            fail(index, "lineage_store", "duplicate consumed edges in the lineage store")
        if sorted(set(store_edges)) == list(run.consumed):
            counts["indexed"] += 1
        else:
            fail(index, "lineage_store", f"store consumed {sorted(set(store_edges))}")

        observed_ids.append(
            _run_identity(
                run,
                status=status,
                arg_digests=got_args,
                file_events=got_files,
                consumed=store_edges,
            )
        )
        if len(failures) == before:
            counts["verified"] += 1

    def digest(ids: list[Any]) -> str:
        return "sha256:" + hashlib.sha256(_canonical(ids).encode()).hexdigest()

    return OracleResult(
        counts=counts,
        failures=failures,
        expected_digest=digest(expected_ids),
        observed_digest=digest(observed_ids),
    )


# ------------------------------------------------------------------------- report


def _percentile(sorted_values: Sequence[float], pct: int) -> float | None:
    """Nearest-rank percentile (rank = ceil(pct/100 * n)); ``None`` for no samples."""
    if not sorted_values:
        return None
    rank = max(1, -(-pct * len(sorted_values) // 100))
    return round(sorted_values[rank - 1], 4)


def _git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("GITHUB_SHA", "unknown")
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and sha else os.environ.get("GITHUB_SHA", "unknown")


def _nova_version() -> str:
    try:
        from importlib.metadata import version

        return version("novafabric")
    except Exception:  # noqa: BLE001 -- a report field, never fatal
        return "unknown"


def verdict_of(plan: Plan, gen: GenerationResult, oracle: OracleResult) -> str:
    if not oracle.ok:
        return "FAIL"
    if gen.stopped_reason is not None or len(gen.executed) < len(plan.runs):
        return "INCOMPLETE"
    return "PASS"


def build_report(
    plan: Plan,
    gen: GenerationResult,
    oracle: OracleResult,
    *,
    limits: Limits,
    command: Sequence[str],
) -> dict[str, Any]:
    """The reproducibility manifest: identity, environment, counts, samples, verdict."""
    durations = sorted(gen.durations_s)
    return {
        "schema": REPORT_SCHEMA,
        "verdict": verdict_of(plan, gen, oracle),
        "fixture": {"seed": plan.spec.seed, "plan_digest": plan.digest, "spec": asdict(plan.spec)},
        "harness": {
            "script_sha256": _sha256_file(Path(__file__).resolve()),
            "git_sha": _git_sha(),
            "novafabric_version": _nova_version(),
            "python": platform.python_version(),
            "platform": f"{platform.system()} {platform.machine()}",
            "cpu_count": os.cpu_count(),
        },
        "command": list(command),
        "limits": asdict(limits),
        "stopped_reason": gen.stopped_reason,
        "not_run": len(plan.runs) - len(gen.executed),
        "counts": oracle.counts,
        "content": {
            "expected_digest": oracle.expected_digest,
            "observed_digest": oracle.observed_digest,
        },
        "bytes_written": gen.bytes_written,
        "timing": {
            "method": "wall-clock seconds per @agent call (capture + finalise), "
            "nearest-rank percentiles; informational, not a threshold",
            "samples": len(durations),
            "total_s": round(gen.elapsed_s, 4),
            "p50_s": _percentile(durations, 50),
            "p95_s": _percentile(durations, 95),
            "p99_s": _percentile(durations, 99),
        },
        "failures": oracle.failures[:MAX_REPORTED_FAILURES],
        "failures_total": len(oracle.failures),
    }


# ---------------------------------------------------------------------------- CLI


def _isolate(out_dir: Path) -> None:
    """Point every NovaFabric home path at *out_dir* so nothing touches real data."""
    home = out_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ["NOVAFABRIC_HOME"] = str(home)
    os.environ["NOVAFABRIC_AUDIT_LOG_PATH"] = str(home / "audit.jsonl")
    os.environ["NOVA_CAPTURE_LEVEL"] = "standard"
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH"):
        os.environ.pop(name, None)


def _redact_out(args: Sequence[str]) -> list[str]:
    """The command line with the ``--out`` value replaced, so the report holds no local path."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            out.append("<out>")
            skip = False
        elif arg == "--out":
            out.append(arg)
            skip = True
        elif arg.startswith("--out="):
            out.append("--out=<out>")
        else:
            out.append(arg)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    defaults = WorkloadSpec()
    parser = argparse.ArgumentParser(
        description="Seeded synthetic capsule/event/lineage workload with a verification "
        "oracle (CI-sized by default)."
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="empty or absent directory for capsules, home and the report",
    )
    parser.add_argument("--seed", type=int, default=defaults.seed)
    parser.add_argument("--runs", type=int, default=defaults.runs)
    parser.add_argument("--max-tools", type=int, default=defaults.max_tools)
    parser.add_argument("--max-file-events", type=int, default=defaults.max_file_events)
    parser.add_argument("--asset-pool", type=int, default=defaults.asset_pool)
    parser.add_argument("--max-consumed", type=int, default=defaults.max_consumed)
    parser.add_argument("--failure-rate", type=float, default=defaults.failure_rate)
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=Limits.max_bytes,
        help="stop generating once the capsules reach this size",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=Limits.max_seconds,
        help="stop generating after this much wall-clock time",
    )
    args = parser.parse_args(argv)

    out_dir: Path = args.out.resolve()
    if out_dir.exists() and not out_dir.is_dir():
        print(f"error: {out_dir} is not a directory", file=sys.stderr)
        return 2
    if out_dir.exists() and any(out_dir.iterdir()):
        print(f"error: {out_dir} is not empty", file=sys.stderr)
        return 2
    spec = WorkloadSpec(
        seed=args.seed,
        runs=args.runs,
        max_tools=args.max_tools,
        min_tools=min(defaults.min_tools, args.max_tools),
        max_file_events=args.max_file_events,
        asset_pool=args.asset_pool,
        max_consumed=args.max_consumed,
        failure_rate=args.failure_rate,
    )
    limits = Limits(max_bytes=args.max_bytes, max_seconds=args.max_seconds)
    try:
        plan = build_plan(spec)
    except WorkloadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    _isolate(out_dir)
    gen = generate(plan, out_dir, limits)
    oracle = verify(plan, out_dir, gen.executed)
    report = build_report(
        plan,
        gen,
        oracle,
        limits=limits,
        command=["scripts/scale_workload.py", *_redact_out(argv or sys.argv[1:])],
    )
    (out_dir / REPORT_NAME).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    c = report["counts"]
    print(
        f"{report['verdict']}: {c['verified']}/{len(plan.runs)} runs verified "
        f"(plan {plan.digest[:19]}…, seed {spec.seed}); report: {out_dir / REPORT_NAME}"
    )
    for item in report["failures"][:10]:
        print(f"  run {item['run']}: {item['check']}: {item['detail']}", file=sys.stderr)
    return {"PASS": 0, "FAIL": 1, "INCOMPLETE": 3}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
