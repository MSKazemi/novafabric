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
   makes ``@record.tool`` calls, emits ``record.file_event`` events, makes
   synthetic model calls and records asset consumption with
   ``record_asset_consumption`` -- so each run is a real capsule, finalised
   (secret scan, ``lineage.jsonl``, lineage index, ``evidence_digests``) by the
   same path every in-process capture uses. A model call is an ``httpx`` POST
   to a reserved ``.invalid`` host answered by ``httpx.MockTransport``: the
   capture hook records it at ``Client.send``, above the transport, so nothing
   leaves the process. Generation stops between runs at a disk or wall-clock
   budget.
3. :func:`verify` is the oracle. It derives every expectation from the plan
   alone, recomputes every digest with :mod:`hashlib`, and checks the system's
   read-back against it: the capsule on disk, its manifest counts and
   ``evidence_digests``, the recorded tool-argument digests, the model-call
   request and response digests, the file events, ``lineage.jsonl`` and the
   lineage store (``LineageStore.all_edges``). It also checks that no generated
   payload byte reached a capsule, the registry database or the audit log under
   the workload's isolated home at the default capture level. With
   ``public_surfaces=True`` (always, from the command line) it also reads every
   capsule back through the ``nova`` CLI in-process -- ``nova validate``,
   ``nova lineage provenance`` and, for a sealed workload, ``nova verify --json``.

Stdlib plus NovaFabric's own dependencies; no network, no Docker, no service.
The defaults are CI-sized (8 runs, well under a minute). Larger
workloads are opt-in through the flags and stay bounded by ``--max-bytes`` and
``--max-seconds``. Timings in the report are informational samples from the
machine that ran it, never a threshold or a capacity claim.

Usage::

    uv run python scripts/scale_workload.py --out /tmp/wl            # 8 runs, seed 260
    uv run python scripts/scale_workload.py --out /tmp/wl --runs 200 --seed 7

Exit codes: 0 PASS, 1 FAIL, 2 usage error, 3 INCOMPLETE (a budget stopped
generation, the check of the runs, the API read-back or a sweep size).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import platform
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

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
#: DSSE ``payloadType`` of a capsule seal, stated here rather than imported.
SEAL_PAYLOAD_TYPE = "application/vnd.novafabric.capsule+json"
#: Synthetic model endpoint. ``.invalid`` is reserved (RFC 2606) and never resolves;
#: the request is answered in-process by ``httpx.MockTransport``.
MODEL_URL = "http://model.workload.invalid/v1/chat/completions"
MODEL_NAME = "wl-synthetic-model"
MODEL_SYSTEM = "synthetic"
URL_REGISTRY_NAME = "url_registry.yaml"
#: Wire-record extension keys the oracle reads (ADR-0324 generic-wire records).
_WIRE_REQUEST_EXT = "io.novafabric.wire.request"
_WIRE_RESPONSE_EXT = "io.novafabric.wire.response"
_API_SURFACE_EXT = "io.novafabric.api_surface"
_RECORD_ROLE_EXT = "io.novafabric.record_role"

#: Hard upper bounds for one invocation -- a typo must not fill a disk.
HARD_MAX_RUNS = 10_000
HARD_MAX_TOOLS_PER_RUN = 64
HARD_MAX_FILE_EVENTS_PER_RUN = 64
HARD_MAX_PAYLOAD_BYTES = 1 << 20
HARD_MAX_ASSET_POOL = 10_000
HARD_MAX_MODEL_CALLS_PER_RUN = 64
#: Largest single file the payload scan reads (in 1 MiB chunks); a bigger file
#: fails the scan rather than being skipped.
MAX_SCAN_FILE_BYTES = 1 << 30
_SCAN_CHUNK = 1 << 20
#: Failures listed in the report; the counts stay exact beyond it.
MAX_REPORTED_FAILURES = 50
#: What no run of this harness exercises, written into every report so a PASS is
#: not read as covering it. ``sealing`` is listed only for an unsealed run.
#: Mirrors "What it does not cover" in docs/ops/synthetic-workload.md.
NOT_COVERED: dict[str, str] = {
    "tenants": "no tenant dimension: the local write path records no tenant, "
    "so tenant isolation is not generated or checked",
    "server_mode": "server mode, Postgres, object storage and concurrent writers",
    "sealing": "capsules were not sealed (see --seal)",
    "timestamps_and_kms": "RFC 3161 timestamps and KMS-backed signing keys",
    "model_providers": "real model providers, provider SDK hooks and streamed responses",
    "dashboard_api": "the nova serve /api read path",
    "browser": "browser rendering",
    "rejected_count": "a local in-process write has no ingest step that can refuse a record",
    "capacity": "no operating envelope or capacity claim",
}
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
    #: Synthetic model calls per run: 0..max_model_calls.
    max_model_calls: int = 2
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
                0 <= self.max_model_calls <= HARD_MAX_MODEL_CALLS_PER_RUN,
                f"max_model_calls must be 0..{HARD_MAX_MODEL_CALLS_PER_RUN}",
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
class ModelCallPlan:
    step: int
    response_size: int


@dataclass(frozen=True)
class RunPlan:
    index: int
    tools: tuple[ToolCall, ...]
    file_events: tuple[FileEventPlan, ...]
    consumed: tuple[str, ...]
    fails: bool
    model_calls: tuple[ModelCallPlan, ...] = ()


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
    # Model calls draw from their own stream, so adding them left every other
    # planned value of a given seed unchanged.
    model_rng = random.Random(f"{spec.seed}/model-calls")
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
        fails = rng.random() < spec.failure_rate
        model_calls = tuple(
            ModelCallPlan(
                step=s,
                response_size=model_rng.choices(spec.payload_sizes, spec.payload_weights)[0],
            )
            for s in range(model_rng.randint(0, spec.max_model_calls))
        )
        runs.append(
            RunPlan(
                index=i,
                tools=tools,
                file_events=files,
                consumed=consumed,
                fails=fails,
                model_calls=model_calls,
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


def model_request_body(run: int, call: ModelCallPlan) -> bytes:
    """The exact request body of one planned model call (compact, sorted-key JSON).

    The prompt text is synthetic and deliberately carries no
    :data:`PAYLOAD_MARKER`: model-call records keep their messages at every
    capture level (see ``docs/ops/synthetic-workload.md``), so the payload-leak
    check covers tool arguments only.
    """
    body = {
        "model": MODEL_NAME,
        "messages": [{"role": "user", "content": f"wl-prompt-{run:05d}-{call.step:02d}"}],
    }
    return _canonical(body).encode("utf-8")


def model_response_body(run: int, call: ModelCallPlan) -> bytes:
    """The exact response body the mock endpoint returns for one planned call."""
    head = f"wl-answer-{run:05d}-{call.step:02d}-"
    content = head + "y" * max(0, call.response_size - len(head))
    body = {
        "id": f"wl-{run:05d}-{call.step:02d}",
        "object": "chat.completion",
        "model": MODEL_NAME,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
    }
    return _canonical(body).encode("utf-8")


def expected_request_digest(body: bytes) -> str:
    """Independent recomputation of ``io.novafabric.wire.request.digest`` (ADR-0324).

    sha256 over compact sorted-key JSON of ``{"q": <canonical query>, "b": <canonical
    body>}``; the synthetic URL has no query and the body is a JSON object without
    volatile keys, so ``q`` is ``[]`` and ``b`` is the body re-serialised sorted and
    compact. Written from that definition, not imported.
    """
    canonical_body = json.dumps(
        json.loads(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    material = json.dumps(
        {"q": [], "b": canonical_body}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def url_registry_text() -> str:
    """A URL registry that classifies only :data:`MODEL_URL` as a model host."""
    return (
        "# Written by scripts/scale_workload.py: the synthetic model host only.\n"
        'schema_version: "0.1.0"\n'
        "patterns:\n"
        "  - match: '^http://model\\.workload\\.invalid/'\n"
        "    match_kind: regex\n"
        f'    gen_ai_system: "{MODEL_SYSTEM}"\n'
        '    transport: "http"\n'
    )


def write_url_registry(home: Path) -> Path:
    """Write the workload's URL registry under *home* and return its path."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / URL_REGISTRY_NAME
    path.write_text(url_registry_text(), encoding="utf-8")
    return path


# --------------------------------------------------------------------- generation


@dataclass(frozen=True)
class Limits:
    """Budgets checked between runs; generation stops cleanly when one is spent.

    ``max_seconds`` bounds generation only. ``max_oracle_seconds`` is the
    oracle's own budget (checks and CLI read-back), checked between capsules: when
    it is spent, the capsules not yet checked are counted ``not_verified`` and the
    verdict is ``INCOMPLETE``, never ``PASS``.
    """

    max_bytes: int = 64 << 20
    max_seconds: float = 120.0
    max_oracle_seconds: float = 300.0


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
    import httpx

    from novafabric.capture import record
    from novafabric.capture.hooks._url_registry import load_url_registry
    from novafabric.registry.service import record_asset_consumption
    from novafabric.sdk.agent import agent

    if any(run.model_calls for run in plan.runs) and not load_url_registry().is_known(MODEL_URL):
        raise WorkloadError(
            f"the active URL registry does not classify {MODEL_URL}; point "
            "NOVAFABRIC_URL_REGISTRY at write_url_registry(<home>) (the CLI does this)"
        )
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
            if run.model_calls:
                _model_calls(httpx, run)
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


def _model_calls(httpx: Any, run: RunPlan) -> None:
    """Make *run*'s planned model calls against an in-process mock endpoint.

    The mock answers only the exact planned request bodies; anything else gets a
    404, which the oracle then reports. No socket is opened.
    """
    answers = {
        model_request_body(run.index, c): model_response_body(run.index, c) for c in run.model_calls
    }

    def handler(request: Any) -> Any:
        body = answers.get(request.content)
        if body is None:
            return httpx.Response(404, content=b"{}")
        return httpx.Response(200, headers={"content-type": "application/json"}, content=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for call in run.model_calls:
            response = client.post(
                MODEL_URL,
                content=model_request_body(run.index, call),
                headers={"content-type": "application/json"},
            )
            response.read()


# ------------------------------------------------------------------------- oracle


@dataclass
class OracleResult:
    counts: dict[str, int]
    failures: list[dict[str, Any]]
    expected_digest: str
    observed_digest: str
    #: Why the oracle stopped before checking every executed run (its budget).
    stopped_reason: str | None = None

    @property
    def ok(self) -> bool:
        return not self.failures and self.expected_digest == self.observed_digest


#: The JSONL streams the oracle reads records from.
_ORACLE_STREAMS = ("tool-calls.jsonl", "model-calls.jsonl", "file_events.jsonl", "lineage.jsonl")


def _read_jsonl(path: Path) -> list[dict[str, Any]] | None:
    """The JSON-object records of *path*; a line that is not one is skipped here
    and reported by :func:`_jsonl_errors`, so a damaged stream fails, never crashes."""
    if not path.is_file() or path.is_symlink():
        return None
    out: list[dict[str, Any]] = []
    # Split on "\n" only: str.splitlines() also breaks on U+2028, U+0085 and
    # friends, which are legal inside a JSON string.
    for line in path.read_bytes().decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def _jsonl_errors(capsule: Path) -> list[str]:
    """Why a stream the oracle reads is damaged: a partial last line, or a line
    that is not a JSON object. Empty when every stream is whole."""
    errors: list[str] = []
    for name in _ORACLE_STREAMS:
        path = capsule / name
        if not path.is_file() or path.is_symlink():
            continue
        lines = path.read_bytes().split(b"\n")
        # A whole stream ends with "\n", so the last split piece is empty. Anything
        # else is a partial record: reported once here, not again as bad JSON.
        if lines[-1]:
            errors.append(f"{name}: the last line has no newline (a partial record)")
        lines.pop()
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if not isinstance(record, dict):
                errors.append(f"{name}:{number} is not a JSON object")
                break
    return errors


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _file_contains(path: Path, needle: bytes) -> bool:
    """Whether *path* holds *needle*: a read-only scan in bounded chunks.

    Reads at most :data:`MAX_SCAN_FILE_BYTES`; a larger file raises
    :class:`WorkloadError` so an unscanned file is never reported clean.
    """
    if path.stat().st_size > MAX_SCAN_FILE_BYTES:
        raise WorkloadError(f"{path.name} is larger than the {MAX_SCAN_FILE_BYTES}-byte scan bound")
    keep = len(needle) - 1
    tail = b""
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_SCAN_CHUNK), b""):
            window = tail + chunk
            if needle in window:
                return True
            tail = window[-keep:] if keep else b""
    return False


def _regular_files(root: Path) -> list[Path]:
    """Every regular, non-symlink file under *root*, sorted."""
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())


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
    model_calls: Iterable[tuple[Any, ...]],
    consumed: Iterable[str],
) -> Any:
    """What one run is, independent of run ids and timestamps."""
    return {
        "index": run.index,
        "status": status,
        "arguments": list(arg_digests),
        "file_events": [list(fe) for fe in file_events],
        "model_calls": [list(mc) for mc in model_calls],
        "consumed": sorted(consumed),
    }


def _store_edges(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    """``lineage_edges`` rows by run, read with :mod:`sqlite3`, not the product's store.

    A missing or unreadable database yields no edges, so every run fails its
    lineage-store check.
    """
    by_run: dict[str, list[dict[str, Any]]] = {}
    try:
        with contextlib.closing(
            sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        ) as conn:
            rows = conn.execute("SELECT capsule_run_id, payload FROM lineage_edges").fetchall()
        for run_id, payload in rows:
            by_run.setdefault(str(run_id), []).append(
                {"capsule_run_id": run_id, "payload": json.loads(payload)}
            )
    except (sqlite3.Error, ValueError, TypeError):
        return {}
    return by_run


def _seal_error(capsule: Path, trusted_cert: Path) -> str | None:
    """Why *capsule*'s seal does not verify and bind it, or ``None`` when it does.

    Recomputed without any NovaSeal code: the DSSE v1 pre-authentication
    encoding is written here from the DSSE specification, the signature is
    checked under the key of *trusted_cert* (the workload's own identity, never
    the certificate the envelope carries), and the signed manifest and
    ``evidence_digests`` are compared with the files on disk. The Merkle log is
    not checked here; ``nova verify`` in the CLI read-back covers it.
    """
    from novafabric import _bounded_yaml

    dsse = capsule / ".seal" / "manifest.dsse"
    if not dsse.is_file() or dsse.is_symlink():
        return "no .seal/manifest.dsse"
    try:
        envelope = json.loads(dsse.read_bytes())
        kind = envelope["payloadType"]
        if kind != SEAL_PAYLOAD_TYPE:
            return f"unexpected payloadType {kind!r}"
        payload = base64.b64decode(envelope["payload"], validate=True)
        (entry,) = envelope["signatures"]
        signature = base64.b64decode(entry["sig"], validate=True)
        key = x509.load_pem_x509_certificate(trusted_cert.read_bytes()).public_key()
        if not isinstance(key, ec.EllipticCurvePublicKey):
            return "the trusted certificate does not hold an EC key"
        pae = b"DSSEv1 %d %b %d %b" % (len(kind.encode()), kind.encode(), len(payload), payload)
        key.verify(signature, pae, ec.ECDSA(hashes.SHA256()))

        signed = json.loads(payload)
        signed.pop("_novaseal", None)
        manifest_text = (capsule / "capsule.yaml").read_text(encoding="utf-8")
        if signed != _bounded_yaml.safe_load(manifest_text):
            return "capsule.yaml differs from the signed manifest"
        digests = signed["evidence_digests"]
        on_disk = _evidence_files(capsule)
        if sorted(on_disk) != sorted(digests):
            return "files on disk differ from the signed evidence_digests"
        changed = [
            rel
            for rel, path in on_disk.items()
            if path.is_symlink() or _sha256_file(path) != digests[rel]["sha256"]
        ]
    except InvalidSignature:
        return "signature does not verify under the workload's certificate"
    except Exception as exc:  # noqa: BLE001 -- an unreadable seal is a failed seal
        return f"seal verification raised {type(exc).__name__}: {exc}"
    return f"signed digest mismatch: {', '.join(changed)}" if changed else None


class _NovaCli:
    """Run ``nova`` sub-commands in-process against the workload's isolated home.

    The same Typer app the ``nova`` console script runs (``novafabric.cli.main``),
    converted to its Click command once and invoked through Click's test runner,
    so a few hundred calls pay neither interpreter start-up nor Typer's per-call
    command build. Every call gets an explicit environment: the home, the
    registry database and the audit log of the workload, never the caller's.
    """

    def __init__(self, home: Path, db_path: Path) -> None:
        import typer
        from click.testing import CliRunner

        from novafabric.cli.main import app

        self._command = typer.main.get_command(app)
        self._runner = CliRunner()
        self._env: dict[str, str | None] = {
            "NOVAFABRIC_HOME": str(home),
            "NOVAFABRIC_DB_PATH": str(db_path),
            "NOVAFABRIC_AUDIT_LOG_PATH": str(home / "audit.jsonl"),
            "NOVAFABRIC_CAPSULE_DIR": None,
            # --seal-config is passed explicitly when the workload is sealed.
            "NOVAFABRIC_SEAL_CONFIG": None,
        }

    def __call__(self, *args: str) -> tuple[int, str, str | None]:
        """``(exit_code, stdout, crash)``; *crash* names an exception that was not an exit."""
        # ``result.stdout`` is stdout alone (stderr is kept apart) from Click 8.2 on;
        # uv.lock pins click 8.4.x, so a warning on stderr never breaks the JSON parse.
        result = self._runner.invoke(self._command, list(args), env=self._env, prog_name="nova")
        exc = result.exception
        crash = None if exc is None or isinstance(exc, SystemExit) else type(exc).__name__
        return result.exit_code, result.stdout, crash


def _public_surface_errors(
    cli: _NovaCli, cap: Path, run: RunPlan, *, sealed: bool, seal_config: Path | None
) -> dict[str, str | None]:
    """Read one capsule back through the ``nova`` CLI; ``{check: error-or-None}``.

    ``cli_validate``: ``nova validate <capsule>`` exits 0. ``cli_lineage``:
    ``nova lineage provenance <run_id> --kind run --depth 1 --edge-type consumed
    --output json`` names exactly the planned consumed assets. ``cli_verify``
    (sealed workloads only): ``nova verify --json <capsule>`` exits 0 and reports
    the capsule sealed, valid and bound.
    """
    errors: dict[str, str | None] = {}

    code, _out, crash = cli("validate", str(cap))
    errors["cli_validate"] = (
        None
        if code == 0 and crash is None
        else f"nova validate exited {code} ({crash or 'no crash'})"
    )

    code, out, crash = cli(
        "lineage", "provenance", cap.name, "--kind", "run", "--depth", "1",
        "--edge-type", "consumed", "--output", "json",
    )  # fmt: skip
    got: list[str] | None = None
    if code == 0 and crash is None:
        try:
            nodes = json.loads(out)
            got = sorted(
                str(json.loads(n["payload"]).get("asset_ref"))
                for n in nodes
                if isinstance(n, dict) and n.get("kind") == "asset"
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            got = None
    if got is None:
        errors["cli_lineage"] = f"nova lineage provenance exited {code} ({crash or 'unparseable'})"
    elif got != sorted(run.consumed):
        errors["cli_lineage"] = f"nova lineage provenance names {got}"
    else:
        errors["cli_lineage"] = None

    if sealed:
        argv = ["verify", "--json", str(cap)]
        if seal_config is not None:
            argv[1:1] = ["--seal-config", str(seal_config)]
        code, out, crash = cli(*argv)
        try:
            body = json.loads(out) if code in (0, 1) and crash is None else {}
        except ValueError:
            body = {}
        bound = isinstance(body, dict) and all(
            body.get(k) is True for k in ("sealed", "valid", "capsule_binding_ok")
        )
        errors["cli_verify"] = (
            None
            if code == 0 and bound
            else f"nova verify exited {code} ({crash or 'not sealed, valid and bound'})"
        )
    return errors


def _model_call_identity(record: dict[str, Any]) -> tuple[Any, ...]:
    """What the oracle compares of one recorded model call."""
    ext = record.get("extensions") or {}
    request = ext.get(_WIRE_REQUEST_EXT) or {}
    response = ext.get(_WIRE_RESPONSE_EXT) or {}
    chunks = response.get("chunks")
    body_digest = (
        _sha256_bytes("".join(chunks).encode("utf-8"))
        if isinstance(chunks, list) and all(isinstance(c, str) for c in chunks)
        else None
    )
    return (
        record.get("gen_ai.request.model"),
        ext.get(_API_SURFACE_EXT),
        ext.get(_RECORD_ROLE_EXT),
        request.get("digest"),
        response.get("status"),
        body_digest,
    )


def _expected_model_call(run: int, call: ModelCallPlan) -> tuple[Any, ...]:
    return (
        MODEL_NAME,
        "generic-wire",
        "logical",
        expected_request_digest(model_request_body(run, call)),
        200,
        _sha256_bytes(model_response_body(run, call)),
    )


def verify(
    plan: Plan,
    out_dir: Path,
    executed: Sequence[int],
    db_path: Path | None = None,
    home: Path | None = None,
    *,
    sealed: bool = False,
    public_surfaces: bool = False,
    max_seconds: float | None = None,
) -> OracleResult:
    """Check every executed run of *plan* under *out_dir* against the plan.

    Counts: ``generated`` (runs executed), ``acknowledged`` (exactly one capsule
    directory), ``durable`` (a parseable ``capsule.yaml`` naming its run and
    carrying ``evidence_digests``), ``indexed`` (the lineage store holds exactly
    the planned edges), ``verified`` (every check passed), ``failed_as_planned``,
    ``missing``, ``partial``, ``duplicate``, ``tampered`` (a byte on disk differs
    from its recorded digest, or a file is unlisted) and ``payload_leaks``.

    *home* (default ``out_dir/home``) is the workload's isolated NovaFabric home:
    every regular file under it -- the registry database with its WAL files and
    the audit log -- is scanned read-only for payload bytes too
    (``home_files_scanned``, ``home_payload_leaks``). The scan must include the
    registry database whenever a run executed, so it can never pass vacuously.

    With *sealed*, every capsule must also carry a NovaSeal seal that verifies
    (signature and Merkle-log integrity, via NovaFabric's own verifier and the
    home's ``novaseal.yaml``) and that binds this capsule directory: the signed
    manifest and ``evidence_digests`` match the files on disk (``sealed``).

    With *public_surfaces*, every durable capsule is also read back through the
    ``nova`` CLI (:func:`_public_surface_errors`): ``nova validate``
    (``cli_validated``), ``nova lineage provenance`` against the lineage index at
    *db_path* (default ``<home>/registry.db``; ``cli_lineage_matched``) and, when
    *sealed*, ``nova verify --json`` (``cli_seal_verified``). These run before the
    home scan, so anything the CLI writes under the home is scanned too.

    *max_seconds* bounds the per-capsule checks; it is checked between capsules.
    When it is spent, the remaining runs are counted ``not_verified`` and left out
    of both content digests, and ``stopped_reason`` says why (the verdict is then
    ``INCOMPLETE``). The home scan still runs.
    """
    from novafabric import _bounded_yaml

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
            "home_files_scanned",
            "home_payload_leaks",
            "sealed",
            "cli_validated",
            "cli_lineage_matched",
            "cli_seal_verified",
            "not_verified",
        ),
        0,
    )
    failures: list[dict[str, Any]] = []
    expected_ids: list[Any] = []
    observed_ids: list[Any] = []
    t_start = time.monotonic()
    stopped_reason: str | None = None
    marker = PAYLOAD_MARKER.encode()
    home_dir = home if home is not None else out_dir / "home"
    registry_db = db_path if db_path is not None else home_dir / "registry.db"
    edges_by_run = _store_edges(registry_db)
    trusted_cert = home_dir / "keys" / "novaseal" / "signing.crt.pem"
    cli = (
        _NovaCli(home_dir, registry_db)
        if public_surfaces
        else None
    )
    seal_config: Path | None = home_dir / "novaseal.yaml"
    if seal_config is not None and not seal_config.is_file():
        seal_config = None
    surface_counts = {
        "cli_validate": "cli_validated",
        "cli_lineage": "cli_lineage_matched",
        "cli_verify": "cli_seal_verified",
    }

    def fail(run: int | None, check: str, detail: str) -> None:
        failures.append({"run": run, "check": check, "detail": detail[:300]})

    plan_by_index = {r.index: r for r in plan.runs}
    for position, index in enumerate(executed):
        if max_seconds is not None and time.monotonic() - t_start >= max_seconds:
            counts["not_verified"] = len(executed) - position
            stopped_reason = f"oracle time budget reached ({max_seconds} s)"
            break
        run = plan_by_index[index]
        counts["generated"] += 1
        want_status = "failure" if run.fails else "success"
        want_args = [expected_argument_digest(tool_arguments(index, c)) for c in run.tools]
        want_files = [(f.operation, f.path, f.size_bytes) for f in run.file_events]
        want_models = [_expected_model_call(index, c) for c in run.model_calls]
        expected_ids.append(
            _run_identity(
                run,
                status=want_status,
                arg_digests=want_args,
                file_events=want_files,
                model_calls=want_models,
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
            try:
                loaded = _bounded_yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 -- a damaged manifest fails the run, below
                loaded = None
            manifest = loaded if isinstance(loaded, dict) else {}
        digests = manifest.get("evidence_digests")
        if manifest.get("run_id") != run_id or not isinstance(digests, dict):
            counts["partial"] += 1
            fail(index, "durable", "capsule.yaml missing, unparseable, or without evidence_digests")
            observed_ids.append(None)
            continue
        counts["durable"] += 1

        if sealed:
            seal_error = _seal_error(cap, trusted_cert)
            if seal_error is None:
                counts["sealed"] += 1
            else:
                fail(index, "seal", seal_error)

        if cli is not None:
            surface = _public_surface_errors(
                cli,
                cap,
                run,
                sealed=sealed,
                seal_config=seal_config,
            )
            for check, error in surface.items():
                if error is None:
                    counts[surface_counts[check]] += 1
                else:
                    fail(index, check, error)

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

        # Content protection: no payload byte in any capsule file (``.seal/`` and
        # ``capsule.yaml`` included).
        leaked: list[str] = []
        for path in _regular_files(cap):
            rel = path.relative_to(cap).as_posix()
            try:
                if _file_contains(path, marker):
                    leaked.append(rel)
            except (OSError, WorkloadError) as exc:
                fail(index, "payload", f"{rel}: not scanned ({exc})")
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
        for reason in _jsonl_errors(cap):
            fail(index, "jsonl", reason)
        tool_records = _read_jsonl(cap / "tool-calls.jsonl") or []
        got_args = [
            (r.get("extensions") or {}).get("io.novafabric.arguments_digest") for r in tool_records
        ]
        if [r.get("tool_name") for r in tool_records] != [TOOL_NAME] * len(run.tools):
            fail(index, "tool_calls", f"{len(tool_records)} records, planned {len(run.tools)}")
        if got_args != want_args:
            fail(index, "tool_arguments", "recorded argument digests differ from the plan")

        if manifest.get("model_call_count") != len(run.model_calls):
            fail(
                index,
                "model_call_count",
                f"manifest says {manifest.get('model_call_count')!r}, "
                f"planned {len(run.model_calls)}",
            )

        # Model calls: order, wire request digest and response body digest.
        model_records = _read_jsonl(cap / "model-calls.jsonl") or []
        got_models = [_model_call_identity(r) for r in model_records]
        if got_models != want_models:
            fail(
                index,
                "model_calls",
                f"{len(got_models)} model-call records, planned {len(want_models)}; "
                "or a recorded request/response digest differs from the plan",
            )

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
                model_calls=got_models,
                consumed=store_edges,
            )
        )
        if len(failures) == before:
            counts["verified"] += 1

    # What the plan did not ask for. Only when every executed run was looked at:
    # after a stop the runs left over would read as unplanned.
    if stopped_reason is None:
        planned_stores = {_run_store(out_dir, index) for index in executed}
        stores_root = out_dir / "capsules"
        extra_stores = (
            sorted(p.name for p in stores_root.iterdir() if p not in planned_stores)
            if stores_root.is_dir()
            else []
        )
        if extra_stores:
            fail(None, "unexpected", f"{len(extra_stores)} unplanned capsule stores, "
                 f"e.g. {extra_stores[:3]}")
        captured_ids = {
            capsule.name
            for store in planned_stores
            if store.is_dir()
            for capsule in store.iterdir()
        }
        extra_rows = sorted(set(edges_by_run) - captured_ids)
        if extra_rows:
            fail(None, "lineage_unexpected", f"lineage rows of {len(extra_rows)} unplanned "
                 f"runs, e.g. {extra_rows[:3]}")

    # Content protection outside the capsules: registry database (+ WAL) and the
    # audit log under the isolated home. Read-only, bounded per file.
    home_files = _regular_files(home_dir) if home_dir.is_dir() else []
    counts["home_files_scanned"] = len(home_files)
    if executed and not any(p.name == "registry.db" for p in home_files):
        fail(None, "home_scan", "no registry.db under the isolated home; the scan would be vacuous")
    for path in home_files:
        rel = path.relative_to(home_dir).as_posix()
        try:
            hit = _file_contains(path, marker)
        except (OSError, WorkloadError) as exc:
            fail(None, "home_scan", f"{rel}: not scanned ({exc})")
            continue
        if hit:
            counts["home_payload_leaks"] += 1
            fail(None, "payload_home", f"payload content found in {rel}")

    def digest(ids: list[Any]) -> str:
        return "sha256:" + hashlib.sha256(_canonical(ids).encode()).hexdigest()

    return OracleResult(
        counts=counts,
        failures=failures,
        expected_digest=digest(expected_ids),
        observed_digest=digest(observed_ids),
        stopped_reason=stopped_reason,
    )


# ------------------------------------------------------------------------- report


# ------------------------------------------------------------- API read-back (experimental)

#: Token for the throwaway in-process app of the read-back; never leaves the process.
API_READBACK_TOKEN = "scale-workload-api-readback"
#: ``GET /api/runs`` page size (the route allows at most 500).
API_READBACK_PAGE = 500
#: Runs also fetched one by one through ``GET /api/runs/{run_id}``.
API_READBACK_DETAIL_SAMPLE = 20
#: At most this many sweep sizes, each within 1..HARD_MAX_RUNS.
MAX_SWEEP_SIZES = 8


def _link_or_copy(src: str, dst: str) -> str:
    """Hard-link *src* to *dst* (no bytes copied); copy when linking is refused."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)
    return dst


def api_readback(
    plan: Plan,
    out_dir: Path,
    executed: Sequence[int],
    *,
    max_seconds: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read the generated capsules back through the in-process ``nova serve`` app.

    EXPERIMENTAL. ``nova serve`` lists the capsules directly under one directory,
    while the workload keeps one store per run, so the capsules are hard-linked
    (copied when linking fails) into ``out_dir/api-readback/capsules`` and served
    from there with an empty, separate registry database: the list is the
    capsule-scan path, not the lineage index, and nothing under the isolated home
    is touched. The app is driven with Starlette's ``TestClient`` (no socket, no
    subprocess). Compared with the plan: the number of runs, the exact set of run
    ids, each run's status (``failure`` for a planned failure, else ``success``)
    and, for a bounded sample, that ``GET /api/runs/{run_id}`` answers 200. Timings
    are returned for the report only; no threshold exists. Returns
    ``(summary, failures)`` where each failure has the oracle's ``{run, check, detail}``
    shape.
    """
    import yaml
    from fastapi.testclient import TestClient

    from novafabric import _bounded_yaml
    from novafabric.serve.app import create_app

    failures: list[dict[str, Any]] = []

    def fail(check: str, detail: str) -> None:
        failures.append({"run": None, "check": check, "detail": detail[:300]})

    plan_by_index = {r.index: r for r in plan.runs}
    root = out_dir / "api-readback" / "capsules"
    root.mkdir(parents=True, exist_ok=True)
    expected: dict[str, str] = {}  # run id -> planned status
    for index in executed:
        store = _run_store(out_dir, index)
        capsules = sorted(p for p in store.iterdir() if p.is_dir()) if store.is_dir() else []
        if len(capsules) != 1:
            fail("api_expected", f"run {index}: {len(capsules)} capsule dirs, cannot be served")
            continue
        try:
            manifest = _bounded_yaml.safe_load(
                (capsules[0] / "capsule.yaml").read_text(encoding="utf-8")
            )
        except (OSError, yaml.YAMLError):
            manifest = None
        run_id = str(manifest.get("run_id")) if isinstance(manifest, dict) else capsules[0].name
        shutil.copytree(capsules[0], root / capsules[0].name, copy_function=_link_or_copy)
        expected[run_id] = "failure" if plan_by_index[index].fails else "success"

    app = create_app(
        token=API_READBACK_TOKEN,
        capsule_dir=root,
        db_path=out_dir / "api-readback" / "registry.db",
        static_dir=None,
    )
    client = TestClient(app)
    # The server refuses a request whose Host is not a loopback name (the test client's
    # default is "testserver"), so send the Host the other serve tests send.
    headers = {"Authorization": f"Bearer {API_READBACK_TOKEN}", "host": "127.0.0.1:4321"}
    t_start = time.monotonic()
    stopped_reason: str | None = None
    listed: dict[str, str | None] = {}
    total: int | None = None
    pages = 0
    max_pages = len(expected) // API_READBACK_PAGE + 2
    while pages < max_pages:
        if max_seconds is not None and time.monotonic() - t_start >= max_seconds:
            stopped_reason = f"api read-back time budget reached ({max_seconds} s)"
            break
        resp = client.get(
            "/api/runs",
            params={"limit": API_READBACK_PAGE, "offset": pages * API_READBACK_PAGE},
            headers=headers,
        )
        pages += 1
        if resp.status_code != 200:
            fail("api_list", f"GET /api/runs answered {resp.status_code}")
            break
        body = resp.json()
        total = body.get("total")
        page = body.get("runs") or []
        for row in page:
            listed[str(row.get("run_id"))] = row.get("status")
        if len(page) < API_READBACK_PAGE:
            break
    list_s = time.monotonic() - t_start

    status_matched = 0
    if stopped_reason is None:
        if total != len(expected):
            fail("api_count", f"API total {total} != {len(expected)} expected runs")
        missing = sorted(set(expected) - set(listed))
        extra = sorted(set(listed) - set(expected))
        if missing:
            fail("api_missing_ids", f"{len(missing)} run ids not listed, e.g. {missing[:3]}")
        if extra:
            fail("api_unexpected_ids", f"{len(extra)} unplanned run ids listed, e.g. {extra[:3]}")
        for run_id, want in expected.items():
            if run_id in listed:
                if listed[run_id] == want:
                    status_matched += 1
                else:
                    fail("api_status", f"{run_id}: status {listed[run_id]!r}, planned {want!r}")

    t_detail = time.monotonic()
    sample = sorted(expected)[:API_READBACK_DETAIL_SAMPLE]
    detail_ok = 0
    if stopped_reason is None:
        for run_id in sample:
            resp = client.get(f"/api/runs/{run_id}", headers=headers)
            if resp.status_code == 200:
                detail_ok += 1
            else:
                fail("api_detail", f"GET /api/runs/{run_id} answered {resp.status_code}")
    summary: dict[str, Any] = {
        "status": "experimental",
        "expected": len(expected),
        "listed": len(listed),
        "total_reported": total,
        "pages": pages,
        "ids_matched": not failures and stopped_reason is None,
        "status_matched": status_matched,
        "detail_checked": len(sample) if stopped_reason is None else 0,
        "detail_ok": detail_ok,
        "stopped_reason": stopped_reason,
        "list_s": round(list_s, 4),
        "detail_s": round(time.monotonic() - t_detail, 4),
    }
    return summary, failures


def parse_sweep_sizes(text: str) -> list[int]:
    """``"10,100,1000"`` -> ``[10, 100, 1000]``; raises :class:`WorkloadError` on bad input."""
    try:
        sizes = [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise WorkloadError(
            f"--ingest-sweep wants comma-separated integers, got {text!r}"
        ) from None
    if not sizes or len(sizes) > MAX_SWEEP_SIZES:
        raise WorkloadError(f"--ingest-sweep wants 1..{MAX_SWEEP_SIZES} sizes")
    for size in sizes:
        if not 1 <= size <= HARD_MAX_RUNS:
            raise WorkloadError(f"--ingest-sweep size {size} is outside 1..{HARD_MAX_RUNS}")
    return sizes


_ISOLATED_ENV = (
    "NOVAFABRIC_HOME",
    "NOVAFABRIC_AUDIT_LOG_PATH",
    "NOVA_CAPTURE_LEVEL",
    "NOVAFABRIC_URL_REGISTRY",
    "NOVAFABRIC_CAPSULE_DIR",
    "NOVAFABRIC_DB_PATH",
    "NOVAFABRIC_SEAL_CONFIG",
    "NOVAFABRIC_CAPTURE_WIRE_RESPONSES",
)


def ingest_sweep(
    spec: WorkloadSpec,
    sizes: Sequence[int],
    out_dir: Path,
    limits: Limits,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate each size in its own isolated sub-home and read it back through the API.

    EXPERIMENTAL and report-only: ``ingest_s`` is the wall-clock time of the
    generation (capture plus finalisation) and is never compared with a threshold.
    The full oracle is not run per size; the API read-back is. The process
    environment is restored afterwards. Returns ``(rows, failures)``.
    """
    saved = {name: os.environ.get(name) for name in _ISOLATED_ENV}
    rows: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    try:
        for size in sizes:
            sub = out_dir / "sweep" / f"n{size}"
            sub.mkdir(parents=True, exist_ok=False)
            _isolate(sub)
            sized = replace(spec, runs=size)
            plan = build_plan(sized)
            gen = generate(plan, sub, limits)
            summary, found = api_readback(
                plan, sub, gen.executed, max_seconds=limits.max_oracle_seconds
            )
            failures.extend({**f, "detail": f"sweep n={size}: {f['detail']}"} for f in found)
            rows.append(
                {
                    "runs": size,
                    "generated": len(gen.executed),
                    "stopped_reason": gen.stopped_reason,
                    "ingest_s": round(gen.elapsed_s, 4),
                    "runs_per_s": (
                        round(len(gen.executed) / gen.elapsed_s, 2) if gen.elapsed_s > 0 else None
                    ),
                    "readback_stopped_reason": summary["stopped_reason"],
                    "api_ids_matched": summary["ids_matched"],
                    "api_list_s": summary["list_s"],
                }
            )
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return rows, failures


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


def _git_dirty() -> bool | None:
    """Whether the tree measured differs from the commit named; ``None`` when unknown."""
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(out.stdout.strip()) if out.returncode == 0 else None


def _memory_bytes() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        return None


def _nova_version() -> str:
    try:
        from importlib.metadata import version

        return version("novafabric")
    except Exception:  # noqa: BLE001 -- a report field, never fatal
        return "unknown"


def _unfinished_checks(
    api_readback_summary: dict[str, Any] | None, sweep: list[dict[str, Any]] | None
) -> list[str]:
    """What of the optional checks a budget stopped before it was done."""
    unfinished: list[str] = []
    if api_readback_summary is not None and api_readback_summary.get("stopped_reason"):
        unfinished.append(str(api_readback_summary["stopped_reason"]))
    for row in sweep or []:
        size = row["runs"]
        if row.get("stopped_reason") or row.get("generated", size) < size:
            unfinished.append(f"sweep n={size}: {row.get('stopped_reason') or 'not all generated'}")
        if row.get("readback_stopped_reason"):
            unfinished.append(f"sweep n={size}: {row['readback_stopped_reason']}")
    return unfinished


def verdict_of(
    plan: Plan,
    gen: GenerationResult,
    oracle: OracleResult,
    *,
    unfinished: Sequence[str] = (),
) -> str:
    if not oracle.ok:
        return "FAIL"
    if gen.stopped_reason is not None or len(gen.executed) < len(plan.runs):
        return "INCOMPLETE"
    if oracle.stopped_reason is not None or oracle.counts.get("not_verified", 0):
        return "INCOMPLETE"
    if unfinished:
        return "INCOMPLETE"
    return "PASS"


def build_report(
    plan: Plan,
    gen: GenerationResult,
    oracle: OracleResult,
    *,
    limits: Limits,
    command: Sequence[str],
    sealed: bool = False,
    public_surfaces: bool = False,
    oracle_s: float | None = None,
    api_readback_summary: dict[str, Any] | None = None,
    sweep: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The reproducibility manifest: identity, environment, counts, samples, verdict."""
    durations = sorted(gen.durations_s)
    unfinished = _unfinished_checks(api_readback_summary, sweep)
    return {
        "schema": REPORT_SCHEMA,
        "verdict": verdict_of(plan, gen, oracle, unfinished=unfinished),
        "fixture": {"seed": plan.spec.seed, "plan_digest": plan.digest, "spec": asdict(plan.spec)},
        "harness": {
            "script_sha256": _sha256_file(Path(__file__).resolve()),
            "git_sha": _git_sha(),
            "novafabric_version": _nova_version(),
            "python": platform.python_version(),
            "platform": f"{platform.system()} {platform.machine()}",
            "cpu_count": os.cpu_count(),
            "git_dirty": _git_dirty(),
            "memory_bytes": _memory_bytes(),
        },
        "command": list(command),
        "limits": asdict(limits),
        "capture": {"level": "standard", "sealed": sealed},
        "public_surfaces": {
            "checked": public_surfaces,
            "commands": (
                ["nova validate", "nova lineage provenance"]
                + (["nova verify --json"] if sealed else [])
                if public_surfaces
                else []
            ),
        },
        "not_covered": [
            {"id": key, "reason": reason}
            for key, reason in NOT_COVERED.items()
            if not (sealed and key == "sealing")
            and not (api_readback_summary is not None and key == "dashboard_api")
        ],
        "stopped_reason": gen.stopped_reason,
        "oracle_stopped_reason": oracle.stopped_reason,
        "unfinished_checks": unfinished,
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
            "oracle_s": None if oracle_s is None else round(oracle_s, 4),
        },
        "failures": oracle.failures[:MAX_REPORTED_FAILURES],
        "failures_total": len(oracle.failures),
        # Present only when --api-readback / --ingest-sweep ran (experimental).
        **({"api_readback": api_readback_summary} if api_readback_summary is not None else {}),
        **(
            {
                "ingest_sweep": {
                    "status": "experimental",
                    "method": "per size: generation wall-clock seconds, then an API "
                    "read-back; informational, not a threshold",
                    "sizes": sweep,
                }
            }
            if sweep is not None
            else {}
        ),
    }


# ---------------------------------------------------------------------------- CLI


def _isolate(out_dir: Path, *, seal: bool = False) -> None:
    """Point every NovaFabric home path at *out_dir* so nothing touches real data.

    With *seal*, also create a throwaway local sealing identity in that home
    (:func:`init_local_identity`, the ``nova seal init`` code path: a fresh P-256
    key, a local CA, ``profile: local`` and no ``tsa_url`` -- no network), so
    every capsule is sealed at finalisation. It lives and dies with ``--out``.
    """
    home = out_dir / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ["NOVAFABRIC_HOME"] = str(home)
    os.environ["NOVAFABRIC_AUDIT_LOG_PATH"] = str(home / "audit.jsonl")
    os.environ["NOVA_CAPTURE_LEVEL"] = "standard"
    os.environ["NOVAFABRIC_URL_REGISTRY"] = str(write_url_registry(home))
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_DB_PATH",
        # A sealing config outside the home would sign with a real key and append
        # to a real Merkle log; the workload only ever seals with its own.
        "NOVAFABRIC_SEAL_CONFIG",
        "NOVAFABRIC_CAPTURE_WIRE_RESPONSES",
    ):
        os.environ.pop(name, None)
    if seal:
        from novafabric.trust.novaseal.local_identity import init_local_identity

        init_local_identity(home)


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
    parser.add_argument("--max-model-calls", type=int, default=defaults.max_model_calls)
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
        help="stop generating after this much wall-clock time (generation only; "
        "the oracle has its own --max-oracle-seconds)",
    )
    parser.add_argument(
        "--max-oracle-seconds",
        type=float,
        default=Limits.max_oracle_seconds,
        help="stop checking after this much wall-clock time; capsules not yet checked "
        "are counted not_verified and the verdict is INCOMPLETE",
    )
    parser.add_argument(
        "--seal",
        action="store_true",
        help="seal every capsule with a throwaway local key created in the isolated "
        "home (offline, no timestamp authority) and verify each seal",
    )
    parser.add_argument(
        "--api-readback",
        action="store_true",
        help="experimental: also list the capsules through the in-process nova serve "
        "/api app and compare run count, ids and status with the plan",
    )
    parser.add_argument(
        "--ingest-sweep",
        metavar="SIZES",
        help="experimental: comma-separated small sizes (e.g. 10,100,1000); each is "
        "generated in its own sub-home and read back through the API. Times are "
        "report-only",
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
        max_model_calls=args.max_model_calls,
        asset_pool=args.asset_pool,
        max_consumed=args.max_consumed,
        failure_rate=args.failure_rate,
    )
    limits = Limits(
        max_bytes=args.max_bytes,
        max_seconds=args.max_seconds,
        max_oracle_seconds=args.max_oracle_seconds,
    )
    try:
        plan = build_plan(spec)
        sweep_sizes = parse_sweep_sizes(args.ingest_sweep) if args.ingest_sweep else None
    except WorkloadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    _isolate(out_dir, seal=args.seal)
    gen = generate(plan, out_dir, limits)
    t_oracle = time.monotonic()
    oracle = verify(
        plan,
        out_dir,
        gen.executed,
        sealed=args.seal,
        public_surfaces=True,
        max_seconds=limits.max_oracle_seconds,
    )
    oracle_s = time.monotonic() - t_oracle
    readback_summary: dict[str, Any] | None = None
    if args.api_readback:
        readback_summary, readback_failures = api_readback(
            plan, out_dir, gen.executed, max_seconds=limits.max_oracle_seconds
        )
        oracle.failures.extend(readback_failures)
    sweep_rows: list[dict[str, Any]] | None = None
    if sweep_sizes is not None:
        sweep_rows, sweep_failures = ingest_sweep(spec, sweep_sizes, out_dir, limits)
        oracle.failures.extend(sweep_failures)
    report = build_report(
        plan,
        gen,
        oracle,
        limits=limits,
        command=["scripts/scale_workload.py", *_redact_out(argv or sys.argv[1:])],
        sealed=args.seal,
        public_surfaces=True,
        oracle_s=oracle_s,
        api_readback_summary=readback_summary,
        sweep=sweep_rows,
    )
    (out_dir / REPORT_NAME).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    c = report["counts"]
    print(
        f"{report['verdict']}: {c['verified']}/{len(plan.runs)} runs verified "
        f"(plan {plan.digest[:19]}…, seed {spec.seed}); report: {out_dir / REPORT_NAME}"
    )
    print("not covered: " + ", ".join(item["id"] for item in report["not_covered"]))
    for item in report["failures"][:10]:
        where = "home" if item["run"] is None else f"run {item['run']}"
        print(f"  {where}: {item['check']}: {item['detail']}", file=sys.stderr)
    return {"PASS": 0, "FAIL": 1, "INCOMPLETE": 3}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
