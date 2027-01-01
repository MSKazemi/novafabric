"""Mixed load against a real ``nova serve`` and ``nova server``: what gives first.

For one disposable machine. Seven lanes run at the same time, each with the same number of
clients, and the number rises step by step until a lane gives:

- ``capture``: runs captured through the SDK into the capsule directory of ``nova serve``;
- ``otlp``: OTLP/JSON traces posted to ``nova serve``;
- ``spool``: events written to a spool, drained by ``novafabric-spool-forwarder`` into NATS;
- ``lineage``: blast-radius and edge queries on ``nova serve``;
- ``dashboard``: the run list, run details, statistics and search of ``nova serve``;
- ``upload``: capsule archives posted to ``nova server``;
- ``server-reads``: the run list, run details and lineage of ``nova server``.

With ``--workspaces N`` the ``upload`` clients take turns in N workspaces of ``nova server``,
each with an API key of its own, and an eighth lane, ``isolation``, keeps asking with one
workspace's key for what is another's. An answer that should have been a refusal ends the run.

``nova server`` runs with Postgres in a container (``--backend sqlite``: without).

In 10 requests of the ``otlp`` and ``upload`` lanes, 6 are new; 1 is sent again after its
answer, 1 is malformed, 1 has a wrong token and 1 loses its answer (the client closes the
connection before reading it) and is sent again. Only new ones count for rates and times.

A lane *gives* at the first step where, compared with the step before, it had errors, was
turned away (429 or 503), dropped spool events, or did not get ``--min-gain`` more work
done although it had more clients. That is an observation about one machine that also runs
the clients. It is not a cause, a capacity claim or a target.

After the load the stored data is compared with what every client was told:

- every accepted run is stored once, complete, with the digests its manifest names;
- nothing that must be refused was accepted, and nothing refused is stored;
- a request with an unknown outcome (a time-out, a lost connection) is stored at most once;
- no reader was shown a listed run that is missing, unfinished or lacks records;
- every accepted run is in the index (list) of its server, and has its one lineage edge;
- every spool event that was not counted as dropped is in the stream; two copies of one
  event are a redelivery (the forwarder is at-least-once), counted but not a failure;
- with ``--workspaces``: each workspace is metered for its own stored uploads and no others,
  its key is refused a stored run of another workspace, and every kind of ``isolation``
  request got the answer it must get at least once.

    # On the VM: 1 minute with containers first, then the measurement
    python scripts/bench_mixed_load.py --out /var/tmp/mixed-pre \\
        --levels 1,2 --seconds 3 --repeats 1 \\
      && python scripts/bench_mixed_load.py --out /var/tmp/mixed

    # Under a minute, no container, two processes
    python scripts/bench_mixed_load.py --out /tmp/mixed-smoke --smoke

Standard library plus NovaFabric's own dependencies (``nats`` and ``postgres`` extras for the
two container arms). Everything is written below ``--out``, which must be empty or absent.

Exit codes: 0 every correctness check passed, 1 one failed, 2 usage error, 3 the run could
not be completed, 129 or 143 it was ended by SIGHUP or SIGTERM. A lane that gave is a
result, not an error.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import os
import platform
import random
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scale_workload import (  # noqa: E402
    _git_sha,
    _nova_version,
    _percentile,
    _sha256_file,
    _store_edges,
)

REPO = Path(__file__).resolve().parents[1]
SCHEMA = "novafabric.mixed-load.report/v1"
SERVE_LANES = ("capture", "otlp", "spool", "lineage", "dashboard")
SERVER_LANES = ("upload", "server-reads")
LANES = (*SERVE_LANES, *SERVER_LANES)
#: Runs only with ``--workspaces``. Paced, so that it is a probe beside the load, not a load.
ISOLATION = "isolation"
ISOLATION_RATE = 5.0
#: Operations that must never be answered with what was asked for (``own-usage``: with more
#: than it asked for). A wrong answer to one of them ends the run.
FOREIGN = ("foreign-usage", "foreign-workspace", "list", "foreign-run", "foreign-upload")
#: What an ``isolation`` client asks, in turn.
PROBES = ("own-usage", *FOREIGN)
GUARDED = frozenset({"wrong-token", *PROBES})
#: Records of every run this script writes; a reader that sees another number saw a part.
SPANS = 5
TOOLS = 4
#: Assets the captured runs share: their fan-in is what the blast-radius query walks.
ASSETS = 25
REQUEST_TIMEOUT_S = 30.0
#: Clients close a connection that was idle this long; uvicorn drops one after 5 s.
IDLE_S = 2.0
POSTGRES_IMAGE = "postgres:16-alpine"
NATS_IMAGE = "nats:2.14.10-alpine"
STREAM = "NOVA_EVIDENCE"
MAX_LISTED = 20
#: Issues of the mixed load this script does not exercise, so that a PASS is not read as it.
NOT_COVERED = {
    "faults": "no crash, power loss, database outage or full disk is injected",
    "tenants": "one credential, one tenant: tenant isolation is not exercised",
    "rate_limits": "nova server runs with its default, no rate limits; only load refusals show",
    "proofs": "capsules are unsealed; no verification or evidence export runs beside the load",
    "remote_clients": "the clients share the machine with the servers and use loopback",
    "browser": "dashboard reads are API requests; nothing is rendered",
    "revocation": "no API key is revoked and no role is taken away during the load",
    "capture_overhead": "the time of a whole captured run, not the overhead added to a call "
    "(scripts/bench_capture_overhead_providers.py measures that)",
}
#: What replaces the two entries above when ``--workspaces`` is set.
NOT_COVERED_WORKSPACES = {
    "tenants": "workspaces of one organization on nova server, by API key: an unbound key and "
    "the server-reads lane see the whole store, which is shared by design. nova serve has one "
    "credential, and Postgres row-level security is not exercised",
    "rate_limits": "nova server runs with limits too high to be reached (metering needs them "
    "on); only load refusals show",
}


class BenchError(Exception):
    """The run cannot start or go on."""


# ---------------------------------------------------------------------------- HTTP


class Http:
    """One keep-alive connection. A failed request has status 0; it is never repeated."""

    def __init__(self, port: int, token: str) -> None:
        self.port, self.token = port, token
        self._conn: http.client.HTTPConnection | None = None
        self._used = 0.0

    def _connection(self) -> http.client.HTTPConnection:
        if self._conn is not None and time.monotonic() - self._used > IDLE_S:
            self.close()
        if self._conn is None:
            self._conn = http.client.HTTPConnection(
                "127.0.0.1", self.port, timeout=REQUEST_TIMEOUT_S
            )
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str = "application/json",
        token: str | None = None,
        workspace: str | None = None,
    ) -> tuple[int, Any]:
        """``(status, answer)``; the answer is the parsed JSON, or the error's name."""
        headers = {
            "Authorization": f"Bearer {self.token if token is None else token}",
            "Content-Type": content_type,
        }
        if workspace is not None:
            headers["X-NovaFabric-Workspace"] = workspace
        try:
            conn = self._connection()
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            data = response.read()
            if response.will_close:
                self.close()
        except (OSError, http.client.HTTPException) as exc:
            self.close()
            return 0, type(exc).__name__
        self._used = time.monotonic()
        try:
            return response.status, json.loads(data)
        except ValueError:
            return response.status, None

    def lose_answer(self, path: str, body: bytes, content_type: str) -> None:
        """Send a whole request and close the connection without reading the answer."""
        self.close()
        with contextlib.suppress(OSError, http.client.HTTPException):
            conn = self._connection()
            conn.request(
                "POST",
                path,
                body,
                {"Authorization": f"Bearer {self.token}", "Content-Type": content_type},
            )
        self.close()


# ------------------------------------------------------------------------- clients


#: One thing a client did: ``kind`` (new, resend, ...), when it began, how long it took,
#: ``outcome`` (ok, busy, unknown, error:<what>, wrong:<what>), the marker that names it in
#: the stored data, and the id the server gave.
Op = dict[str, Any]


def _op(kind: str, begun: float, outcome: str, marker: str = "", run_id: str = "") -> Op:
    return {
        "kind": kind,
        "at": begun,
        "ms": round((time.time() - begun) * 1000, 3),
        "outcome": outcome,
        "marker": marker,
        "id": run_id,
    }


def judge(status: int, expected: Iterable[int]) -> str:
    """The outcome of a request that should have been answered with one of *expected*."""
    if status in expected:
        return "ok"
    if status in (429, 503):
        return "busy"
    if status == 0:
        return "unknown"
    # A success that should have been a refusal is a correctness failure, not an error.
    return f"wrong:{status}" if status < 400 else f"error:{status}"


class Client:
    """One client of one lane; ``step`` does one operation."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.name = f"{spec['lane']}-{spec['number']}"
        self.random = random.Random(f"{spec['seed']}/{self.name}")
        self.count = 0
        self.prepare()

    def prepare(self) -> None:
        """Whatever must be ready before the first timed operation."""

    def step(self) -> list[Op]:
        raise NotImplementedError

    def marker(self) -> str:
        self.count += 1
        return f"wl-{self.name}-{self.count}"

    def run(self, start: float, seconds: float, path: Path) -> int:
        """Work from *start* for *seconds*; the last operation is finished, not cut."""
        time.sleep(max(0.0, start - time.time()))
        pace = 1.0 / self.spec["rate"] if self.spec.get("rate") else 0.0
        done, due = 0, start
        with path.open("w", encoding="utf-8") as out:
            while time.time() < start + seconds:
                for op in self.step():
                    out.write(json.dumps(op) + "\n")
                    done += 1
                if pace:
                    due += pace
                    time.sleep(max(0.0, due - time.time()))
        return done


class PostClient(Client):
    """A client whose requests store a run; what it sends differs by lane."""

    path = ""
    content_type = "application/json"
    created: tuple[int, ...] = (200,)
    again: tuple[int, ...] = (200,)

    def prepare(self) -> None:
        self.http = Http(self.spec["port"], self.spec["token"])
        self.last: tuple[str, bytes, str] | None = None
        self.turn = 0

    def body(self, marker: str) -> bytes:
        raise NotImplementedError

    def bad_body(self) -> bytes:
        raise NotImplementedError

    def run_id(self, marker: str, answer: Any) -> str:
        raise NotImplementedError

    def _post(self, kind: str, marker: str, body: bytes, expected: tuple[int, ...]) -> Op:
        begun = time.time()
        status, answer = self.http.request("POST", self.path, body, self.content_type)
        outcome = judge(status, expected)
        run_id = self.run_id(marker, answer) if outcome == "ok" else ""
        if outcome == "ok" and not run_id:
            outcome = "wrong:no id"
        return _op(kind, begun, outcome, marker, run_id)

    def step(self) -> list[Op]:
        self.turn += 1
        turn = self.turn % 10
        if turn == 2 and self.last is not None:
            marker, body, run_id = self.last
            op = self._post("resend", marker, body, self.again)
            if op["outcome"] == "ok" and op["id"] != run_id:
                op["outcome"] = "wrong:another id"
            return [op]
        if turn == 3:
            begun = time.time()
            status, _ = self.http.request("POST", self.path, self.bad_body(), self.content_type)
            return [_op("malformed", begun, judge(status, (400,)))]
        marker = self.marker()
        body = self.body(marker)
        if turn == 4:
            begun = time.time()
            status, _ = self.http.request(
                "POST", self.path, body, self.content_type, token="not-the-" + "token"
            )
            return [_op("wrong-token", begun, judge(status, (401,)), marker)]
        if turn == 5:
            self.http.lose_answer(self.path, body, self.content_type)
            return [self._post("lost-answer", marker, body, (*self.created, *self.again))]
        op = self._post("new", marker, body, self.created)
        if op["outcome"] == "ok":
            self.last = (marker, body, op["id"])
        return [op]


class OtlpClient(PostClient):
    path = "/api/otlp/v1/traces"

    def body(self, marker: str) -> bytes:
        trace = hashlib.sha256(marker.encode()).hexdigest()
        now = time.time_ns()
        spans = [
            {
                "name": "chat",
                "traceId": trace[:32],
                "spanId": f"{trace[32:44]}{n:04x}",
                "startTimeUnixNano": str(now + n * 1000),
                "endTimeUnixNano": str(now + n * 1000 + 500),
                "attributes": [
                    {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                    {"key": "gen_ai.request.model", "value": {"stringValue": marker}},
                ],
            }
            for n in range(SPANS)
        ]
        return json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}).encode()

    def bad_body(self) -> bytes:
        return self.body("never-stored")[: self.random.randrange(1, 200)]

    def run_id(self, marker: str, answer: Any) -> str:
        return str((answer or {}).get("capsule_id") or "")


def upload_manifest(template: str, run_id: str) -> bytes:
    """*template* (a ``capsule.yaml``) as the manifest of run *run_id*."""
    lines = [
        f"run_id: {run_id}" if line.startswith("run_id: ") else line
        for line in template.splitlines()
    ]
    return ("\n".join(lines) + "\n").encode()


class UploadClient(PostClient):
    path = "/v0/capsules"
    boundary = "nf-mixed-load"
    content_type = f"multipart/form-data; boundary={boundary}"
    created = (201,)
    again = (409,)

    def prepare(self) -> None:
        super().prepare()
        template = Path(self.spec["template"])
        self.manifest = (template / "capsule.yaml").read_text(encoding="utf-8")
        self.files = {
            p.relative_to(template).as_posix(): p.read_bytes()
            for p in sorted(template.rglob("*"))
            if p.is_file() and p.name != "capsule.yaml"
        }

    def _form(self, archive: bytes) -> bytes:
        head = (
            f"--{self.boundary}\r\nContent-Disposition: form-data; "
            'name="capsule"; filename="c.zip"\r\nContent-Type: application/zip\r\n\r\n'
        )
        return head.encode() + archive + f"\r\n--{self.boundary}--\r\n".encode()

    def body(self, marker: str) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("capsule.yaml", upload_manifest(self.manifest, marker))
            for name, data in self.files.items():
                archive.writestr(name, data)
        return self._form(buffer.getvalue())

    def bad_body(self) -> bytes:
        return self._form(b"PK\x03\x04 not an archive")

    def run_id(self, marker: str, answer: Any) -> str:
        # A 409 names the run in its message only; the marker is the run's id.
        got = str((answer or {}).get("run_id") or marker)
        return got if got == marker else ""


def bound_refusal(status: int, answer: Any) -> str:
    """The outcome of a request a workspace-bound key must be refused *because it is bound*."""
    outcome = judge(status, (403,))
    if outcome != "ok":
        return outcome
    error = answer.get("error") if isinstance(answer, dict) else None
    code = str((error or {}).get("code") or "") if isinstance(error, dict) else ""
    # Refused for another reason (a missing role, say): nothing leaked, and nothing shown.
    return "ok" if code.startswith("workspace_binding_") else f"error:403 {code}"


def usage_shown(answer: Any) -> dict[str, int]:
    """Uploads by workspace in an answer of ``GET /v0/usage``."""
    return {
        row["workspace"]: int(row["metrics"]["capsules_created"])
        for row in (answer or {}).get("workspaces") or ()
    }


def own_usage(status: int, answer: Any, slug: str) -> str:
    """The outcome of a bound key's request for its own usage."""
    outcome = judge(status, (200,))
    if outcome == "ok" and not usage_shown(answer).keys() <= {slug}:
        return "wrong:usage of another workspace"
    if outcome == "ok" and {"global", "drift"} & answer.keys():
        return "wrong:usage of the whole server"
    return outcome


class IsolationClient(UploadClient):
    """With one workspace's key: its own usage, then five ways to what is another's."""

    def step(self) -> list[Op]:
        spaces, own = self.spec["workspaces"], self.spec["workspace"]
        kind = PROBES[self.turn % len(PROBES)]
        self.turn += 1
        other = self.random.choice([n for n in range(len(spaces)) if n != own])
        slug, ws_id = spaces[other]
        marker, body = "", None
        if kind == "foreign-upload":  # only its body's marker can show that it was stored
            marker = self.marker()
            body = self.body(marker)
        begun = time.time()
        if kind == "own-usage":
            status, answer = self.http.request("GET", "/v0/usage")
            return [_op(kind, begun, own_usage(status, answer, spaces[own][0]))]
        if body is not None:
            status, answer = self.http.request(
                "POST", self.path, body, self.content_type, workspace=slug
            )
        else:
            path = {
                "foreign-usage": f"/v0/usage?workspace={slug}",
                "foreign-workspace": f"/v0/workspaces/{ws_id}",
                "list": "/v0/capsules?limit=1",
                "foreign-run": f"/v0/capsules/wl-upload-{other}-1",
            }[kind]
            status, answer = self.http.request("GET", path)
        return [_op(kind, begun, bound_refusal(status, answer), marker)]


def _open_capsule() -> Path:
    """The capsule directory of the run being captured by the caller."""
    from novafabric.capture.event_recorder import get_current_recorder

    recorder = get_current_recorder()
    if recorder is None:
        raise BenchError("no run is being captured")
    return Path(recorder._capsule_dir)


class CaptureClient(Client):
    """Real capsules through the SDK: tool calls and one asset consumed, per run."""

    def prepare(self) -> None:
        from novafabric.capture import record
        from novafabric.registry.service import record_asset_consumption
        from novafabric.sdk.agent import agent

        @record.tool(name="mixed_load_tool", mutation_class="read-only")
        def tool(number: int, text: str) -> int:
            return number + len(text)

        self._tool, self._agent, self._consume = tool, agent, record_asset_consumption
        self.store = Path(self.spec["capsules"])

    def step(self) -> list[Op]:
        marker = self.marker()
        asset = f"mixed-load-asset-{self.random.randrange(ASSETS)}@1.0.0"
        text = f"{self.random.getrandbits(4096):x}"

        def body() -> None:
            for number in range(TOOLS):
                self._tool(number, text)
            self._consume(asset, "development", _open_capsule())

        begun = time.time()
        try:
            self._agent(name="mixed-load", version=marker, capsule_dir=self.store)(body)()
        except Exception as exc:  # noqa: BLE001 -- whatever it raises is the measurement
            return [_op("new", begun, f"error:{type(exc).__name__}", marker)]
        return [_op("new", begun, "ok", marker)]


class SpoolClient(Client):
    """Events written to this client's own spool directory, at a steady rate."""

    def prepare(self) -> None:
        from novafabric.capture.spool_sink import SpoolSink

        self.sink = SpoolSink(self.spec["spool"])

    def step(self) -> list[Op]:
        marker = self.marker()
        dropped = self.sink.dropped
        begun = time.time()
        self.sink.emit_event(
            event_type="tool_call",
            run_id=self.name,
            agent_id="mixed-load",
            payload={"marker": marker, "text": f"{self.random.getrandbits(1024):x}"},
        )
        return [_op("new", begun, "dropped" if self.sink.dropped > dropped else "ok", marker)]


def detail_problem(detail: Any) -> str | None:
    """What is missing in the detail ``nova serve`` gave for a run of this script."""
    if not isinstance(detail, dict) or not isinstance(detail.get("manifest"), dict):
        return "no manifest"
    manifest = detail["manifest"]
    if not manifest.get("finished_at"):
        return "unfinished manifest"
    if detail.get("unparsed_lines"):
        return "a cut record"
    imported = manifest.get("capture_mode") == "otel-import"
    kind, planned = ("model_calls", SPANS) if imported else ("tool_calls", TOOLS)
    found = len(detail.get(kind) or ())
    return None if found == planned else f"{found} of {planned} {kind}"


class ReadClient(Client):
    """A client that only reads."""

    def prepare(self) -> None:
        self.http = Http(self.spec["port"], self.spec["token"])
        self.turn = 0

    def _get(self, kind: str, path: str) -> tuple[Op, Any]:
        begun = time.time()
        status, answer = self.http.request("GET", path)
        op = _op(kind, begun, judge(status, (200,)))
        # Without an answer, `answer` is the name of the error: not something to read rows from.
        return op, answer if op["outcome"] == "ok" else None

    def _run(self, path: str, rows: Any, problem: Callable[[Any], str | None]) -> list[Op]:
        """Read one of the listed runs, and hold it to what was written."""
        listed = [row["run_id"] for row in rows or () if row.get("run_id")]
        if not listed:
            return []
        run_id = self.random.choice(listed)
        op, detail = self._get("run", path + run_id)
        op["id"] = run_id
        if op["outcome"] == "error:409":
            op["outcome"] = "busy"  # "changed while reading, retry": said, not half shown
        elif op["outcome"] == "error:404":
            op["outcome"] = "wrong:listed but not found"
        elif op["outcome"] == "ok" and (what := problem(detail)):
            op["outcome"] = f"wrong:{what}"
        return [op]


class DashboardClient(ReadClient):
    def step(self) -> list[Op]:
        self.turn += 1
        if self.turn % 4 == 0:
            return [self._get("stats", "/api/stats")[0]]
        if self.turn % 4 == 2:
            return [self._get("search", "/api/runs/search?limit=50&q=mixed-load")[0]]
        op, page = self._get("list", "/api/runs?limit=100")
        return [op, *self._run("/api/runs/", (page or {}).get("runs"), detail_problem)]


class LineageClient(ReadClient):
    def step(self) -> list[Op]:
        self.turn += 1
        if self.turn % 4 == 0:
            return [self._get("edges", "/api/lineage/edges?limit=200")[0]]
        asset = f"mixed-load-asset-{self.random.randrange(ASSETS)}@1.0.0"
        return [self._get("blast-radius", f"/api/lineage/blast-radius/{asset}")[0]]


def server_detail_problem(detail: Any) -> str | None:
    if not isinstance(detail, dict) or not detail.get("finished_at"):
        return "unfinished manifest"
    found = detail.get("tool_call_count")
    return None if found == TOOLS else f"{found} of {TOOLS} tool_calls"


class ServerReadClient(ReadClient):
    def step(self) -> list[Op]:
        self.turn += 1
        if self.turn % 4 == 0:
            return [self._get("lineage", "/v0/lineage/nodes?limit=100")[0]]
        op, page = self._get("list", "/v0/capsules?limit=100")
        return [op, *self._run("/v0/capsules/", (page or {}).get("items"), server_detail_problem)]


CLIENTS: dict[str, type[Client]] = {
    "capture": CaptureClient,
    "otlp": OtlpClient,
    "spool": SpoolClient,
    "lineage": LineageClient,
    "dashboard": DashboardClient,
    "upload": UploadClient,
    "server-reads": ServerReadClient,
    ISOLATION: IsolationClient,
}


def client_main() -> None:
    """A client in a process of its own: its spec, then a phase, per line of stdin."""
    spec = json.loads(sys.stdin.readline())
    client = CLIENTS[spec["lane"]](spec)
    print("ready", flush=True)
    for line in sys.stdin:
        phase = json.loads(line)
        print(client.run(phase["start"], phase["seconds"], Path(phase["path"])), flush=True)


# ------------------------------------------------------------------- the processes


def clean_env(home: Path, **extra: str) -> dict[str, str]:
    """An environment with nothing of the caller's but the search paths."""
    keep = ("PATH", "PYTHONPATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    for name in ("HOME", "NOVAFABRIC_HOME"):
        env[name] = str(home)
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[name] = str(home / name.lower())
    return env | {"NOVAFABRIC_CAPSULE_DIR": str(home / "capsules")} | extra


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ThreadClients:
    """The clients of the smoke run: threads of this process."""

    def __init__(self) -> None:
        self.clients: list[tuple[dict[str, Any], Client]] = []

    def add(self, spec: dict[str, Any], env: dict[str, str]) -> None:
        self.clients.append((spec, CLIENTS[spec["lane"]](spec)))

    def ready(self) -> None:
        """A thread's client is ready when it is made."""

    def pids(self) -> list[int]:
        return []

    def run(self, start: float, seconds: float, paths: Callable[[dict[str, Any]], Path]) -> None:
        failures: list[str] = []

        def one(spec: dict[str, Any], client: Client) -> None:
            try:
                client.run(start, seconds, paths(spec))
            except Exception as exc:  # noqa: BLE001 -- reported below, in the main thread
                failures.append(f"client {client.name}: {type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=one, args=pair, daemon=True) for pair in self.clients]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(seconds + 4 * REQUEST_TIMEOUT_S)
        if failures or any(t.is_alive() for t in threads):
            raise BenchError("; ".join(failures) or "a client did not end")

    def stop(self) -> None:
        self.clients.clear()


class ProcessClients:
    """The clients of a measurement: a process each, so that they do not share one GIL."""

    def __init__(self, log: Path) -> None:
        self.log = log.open("ab")
        self.clients: list[tuple[dict[str, Any], subprocess.Popen[bytes]]] = []
        self.waiting: list[subprocess.Popen[bytes]] = []

    def add(self, spec: dict[str, Any], env: dict[str, str]) -> None:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--client"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.log,
            bufsize=0,
        )
        self.clients.append((spec, process))
        self.waiting.append(process)
        # Not on the command line, where `ps` shows it: the spec has the client's key.
        assert process.stdin is not None
        process.stdin.write((json.dumps(spec) + "\n").encode())

    def pids(self) -> list[int]:
        return [process.pid for _, process in self.clients]

    def _line(self, process: subprocess.Popen[bytes], seconds: float) -> bytes:
        """The next line of *process*; a client that hangs or dies ends the run."""
        timer = threading.Timer(seconds, process.kill)
        timer.start()
        try:
            assert process.stdout is not None
            line = process.stdout.readline()
        finally:
            timer.cancel()
        if not line:
            raise BenchError(f"a client ended or hung; see {self.log.name}")
        return line

    def ready(self) -> None:
        for process in self.waiting:
            self._line(process, 180)
        self.waiting.clear()

    def run(self, start: float, seconds: float, paths: Callable[[dict[str, Any]], Path]) -> None:
        for spec, process in self.clients:
            phase = {"start": start, "seconds": seconds, "path": str(paths(spec))}
            assert process.stdin is not None
            process.stdin.write((json.dumps(phase) + "\n").encode())
        limit = start + seconds + 4 * REQUEST_TIMEOUT_S
        for _, process in self.clients:
            self._line(process, max(1.0, limit - time.time()))

    def stop(self) -> None:
        for _, process in self.clients:
            assert process.stdin is not None
            process.stdin.close()
        deadline = time.monotonic() + 10  # for all of them: a killed run must end soon
        for _, process in self.clients:
            try:
                process.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        self.clients.clear()
        self.log.close()


def _docker(*args: str, timeout: float = 300) -> str:
    try:
        done = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BenchError(f"docker {args[0]}: {type(exc).__name__}") from exc
    if done.returncode:
        raise BenchError(f"docker {args[0]} failed: {done.stderr.strip()[-400:]}")
    return done.stdout.strip()


def _until(what: str, seconds: float, check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise BenchError(f"{what} was not ready after {seconds:.0f} s")
        time.sleep(0.2)


class Services:
    """The servers, containers and forwarders of a run; ``stop`` ends what it started."""

    def __init__(self, out: Path, args: argparse.Namespace) -> None:
        self.out, self.args = out, args
        self.serve_home, self.server_home = out / "serve-home", out / "server-home"
        self.serve_port = self.server_port = 0
        self.serve_token, self.server_token = "", secrets.token_hex(24)
        #: ``(slug, id, key)`` of every workspace, with ``--workspaces``.
        self.workspaces: list[tuple[str, str, str]] = []
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        self.containers: dict[str, str] = {}
        self.forwarders: list[subprocess.Popen[bytes]] = []
        self.spools: list[Path] = []
        self.dsn = self.nats_url = ""
        self.nats_monitor = 0
        self.not_run: dict[str, str] = {}
        (out / "logs").mkdir()

    # -- nova

    def _start(self, name: str, argv: list[str], env: dict[str, str], port: int) -> None:
        log = self.out / "logs" / f"{name}.log"
        with log.open("ab") as stream:
            process = subprocess.Popen(
                [sys.executable, "-m", "novafabric.cli.main", *argv],
                env=env,
                stdout=stream,
                stderr=stream,
                start_new_session=True,
            )
        self.processes[name] = process

        def listening() -> bool:
            if process.poll() is not None:
                raise BenchError(f"{name} ended with {process.returncode}; see {log}")
            with socket.socket() as sock:
                return sock.connect_ex(("127.0.0.1", port)) == 0

        _until(name, 120, listening)

    def start_serve(self) -> None:
        (self.serve_home / "capsules").mkdir(parents=True)
        self.serve_port = free_port()
        argv = ["serve", "--experimental", "--no-browser", "--port", str(self.serve_port)]
        argv += ["--capsule-dir", str(self.serve_home / "capsules")]
        self._start("nova-serve", argv, clean_env(self.serve_home), self.serve_port)
        self.serve_token = (self.serve_home / ".serve-token").read_text().strip()

    def start_server(self) -> None:
        (self.server_home / "capsules").mkdir(parents=True)
        self.server_port = free_port()
        env = clean_env(self.server_home, NOVAFABRIC_SERVER_TOKEN=self.server_token)
        argv = ["server", "start", "--host", "127.0.0.1", "--port", str(self.server_port)]
        if self.args.backend == "postgres":
            self.start_postgres()
            env |= {
                "NOVAFABRIC_POSTGRES_DSN": self.dsn,
                "NOVAFABRIC_METADATA_DSN": self.dsn,
                "NOVAFABRIC_METADATA_BACKEND": "postgres",
            }
            self.migrate(env)
            argv += ["--backend", "postgres", "--workers", str(self.args.workers)]
        if self.args.workspaces:
            env |= {
                "NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING": "1",
                # Usage is metered only while rate limits are on: on, and out of reach.
                "NOVAFABRIC_SERVER_RATE_LIMITS_ENABLED": "1",
            }
            for limit in ("INGEST", "READ", "ADMIN"):
                env[f"NOVAFABRIC_SERVER_RATE_LIMITS_{limit}_RATE"] = "1000000"
                env[f"NOVAFABRIC_SERVER_RATE_LIMITS_{limit}_BURST"] = "1000000"
        self._start("nova-server", argv, env, self.server_port)
        if self.args.workspaces:
            self.create_workspaces(self.args.workspaces)

    def create_workspaces(self, count: int) -> None:
        """*count* workspaces of the default organization, each with one writer key."""
        admin = Http(self.server_port, self.server_token)

        def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
            data = None if body is None else json.dumps(body).encode()
            status, answer = admin.request(method, path, data)
            if status not in (200, 201):
                raise BenchError(f"{method} {path} answered {status}")
            return answer

        (org,) = call("GET", "/v0/orgs")["orgs"]
        for number in range(count):
            slug = f"mixed-load-{number}"
            made = call(
                "POST", "/v0/workspaces", {"org_id": org["id"], "slug": slug, "name": slug}
            )
            key = call(
                "POST",
                "/v0/api-keys",
                {"owner": f"svc:{slug}", "roles": ["writer"], "workspace": slug},
            )
            self.workspaces.append((slug, made["workspace"]["id"], key["key"]))
        admin.close()

    def migrate(self, env: dict[str, str]) -> None:
        for track in (["--track", "registry"], []):
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "novafabric.cli.main",
                    "db",
                    "upgrade",
                    *track,
                    "--backend",
                    "postgres",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            (self.out / "logs" / "migrate.log").open("a").write(done.stdout + done.stderr)
            if done.returncode:
                raise BenchError(f"nova db upgrade failed; see {self.out / 'logs/migrate.log'}")

    # -- containers

    def _container(self, name: str, image: str, options: list[str], command: list[str]) -> None:
        label = f"nf-mixed-{name}-{secrets.token_hex(4)}"
        self.containers[name] = label  # before the start: a failed one is removed too
        _docker("run", "-d", "--name", label, *options, image, *command)

    def _published(self, name: str, port: int) -> int:
        return int(
            _docker("port", self.containers[name], f"{port}/tcp").splitlines()[0].rsplit(":", 1)[1]
        )

    def start_postgres(self) -> None:
        import psycopg

        password = secrets.token_hex(16)
        env_file = self.out / "postgres.env"  # not on a command line, where `ps` shows it
        env_file.touch(mode=0o600)
        env_file.write_text(f"POSTGRES_PASSWORD={password}\n")
        self._container(
            "postgres",
            POSTGRES_IMAGE,
            ["--env-file", str(env_file), "--shm-size", "1g", "-p", "127.0.0.1::5432"],
            [],
        )
        port = self._published("postgres", 5432)
        self.dsn = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"

        def answers() -> bool:
            try:
                psycopg.connect(self.dsn, connect_timeout=2).close()
            except psycopg.Error:
                return False
            return True

        _until("Postgres", 90, answers)

    def start_drain(self) -> None:
        """Build the forwarder and start NATS; without them the spool is written, not drained."""
        conf = self.out / "nats"
        conf.mkdir()
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-days",
                "2",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-addext",
                "keyUsage=critical,keyCertSign,digitalSignature",
                "-keyout",
                str(conf / "hub.key"),
                "-out",
                str(conf / "hub.crt"),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        token = "nf" + secrets.token_hex(32)
        config = conf / "nats.conf"
        config.touch(mode=0o600)
        config.write_text(
            'listen: "0.0.0.0:4222"\nhttp: "0.0.0.0:8222"\n'
            'tls { cert_file: "/conf/hub.crt", key_file: "/conf/hub.key" }\n'
            f'authorization {{ token: "{token}" }}\njetstream {{ store_dir: "/data" }}\n'
        )
        self._container(
            "nats",
            NATS_IMAGE,
            ["-v", f"{conf}:/conf:ro", "-p", "127.0.0.1::4222", "-p", "127.0.0.1::8222"],
            ["-c", "/conf/nats.conf"],
        )
        self.nats_url = f"tls://{token}@127.0.0.1:{self._published('nats', 4222)}"
        self.nats_monitor = self._published("nats", 8222)
        _until("NATS", 60, lambda: self.stream_messages() is not None)
        dockerfile = REPO / "deploy/hpc/slurm-testbed/forwarder.Dockerfile"
        _docker(
            "build",
            "-q",
            "-f",
            str(dockerfile),
            "-o",
            str(self.out / "bin"),
            str(REPO / "collector"),
            timeout=1200,
        )

    def stream_messages(self) -> int | None:
        """Messages in the destination, or None when NATS does not answer."""
        conn = http.client.HTTPConnection("127.0.0.1", self.nats_monitor, timeout=5)
        try:
            conn.request("GET", "/jsz")
            return int(json.loads(conn.getresponse().read())["messages"])
        except (OSError, http.client.HTTPException, ValueError, KeyError):
            return None
        finally:
            conn.close()

    def _forwarder(self, spool: Path, *options: str) -> subprocess.Popen[bytes]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "NOVA_NATS_URL": self.nats_url,
            "NOVAFABRIC_SPOOL_NATS_CA": str(self.out / "nats/hub.crt"),
            "NOVAFABRIC_SPOOL_CREATE_STREAM": "1",
        }
        with (self.out / "logs/forwarder.log").open("ab") as log:
            return subprocess.Popen(
                [str(self.out / "bin/novafabric-spool-forwarder"), "--spool", str(spool), *options],
                env=env,
                stdout=log,
                stderr=log,
            )

    def spool(self, number: int) -> Path:
        path = self.out / "spool" / f"s{number}"
        path.mkdir(parents=True)
        self.spools.append(path)
        if self.nats_url:
            self.forwarders.append(self._forwarder(path))
        return path

    def drain(self) -> float:
        """End the resident forwarders, then drain every spool to its end; the seconds taken."""
        begun = time.monotonic()
        dead = sum(1 for process in self.forwarders if process.poll() is not None)
        if dead:
            self.not_run["spool-drain"] = f"{dead} forwarder(s) ended by themselves; see the log"
        for process in self.forwarders:
            process.terminate()
        for process in self.forwarders:
            process.wait(60)
        self.forwarders.clear()
        for spool in self.spools:
            last = self._forwarder(
                spool, "--drain-until-empty", "--max-passes", "10000", "--drain-timeout", "600s"
            )
            self.forwarders.append(last)  # so that ``stop`` ends it when the wait is cut short
            code = last.wait(660)
            if code:
                raise BenchError(f"the final drain of {spool.name} ended with {code}")
        return time.monotonic() - begun

    # -- measuring

    def roots(self) -> dict[str, int]:
        """The first process of every service."""
        found = {name: process.pid for name, process in self.processes.items()}
        for name, label in self.containers.items():
            found[name] = int(_docker("inspect", "-f", "{{.State.Pid}}", label, timeout=30))
        return found

    def stop(self, only: str | None = None) -> None:
        if only is None:
            for process in self.forwarders:
                process.kill()
                process.wait()
            for label in self.containers.values():
                with contextlib.suppress(BenchError):
                    _docker("rm", "-f", "-v", label)
            self.containers.clear()
        for name in [only] if only else list(self.processes):
            process = self.processes.pop(name)
            with contextlib.suppress(ProcessLookupError):
                process.send_signal(signal.SIGTERM)
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)  # its own session, see _start
                process.wait()


# ----------------------------------------------------------------- the host's numbers


def _stats() -> dict[int, tuple[int, int]]:
    """``{pid: (parent, CPU ticks)}`` of every process."""
    table = {}
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            try:
                fields = Path(entry.path, "stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue  # it ended in the meantime
            table[int(entry.name)] = (int(fields[1]), int(fields[11]) + int(fields[12]))
    return table


def _tree(table: dict[int, tuple[int, int]], roots: Iterable[int]) -> set[int]:
    children: dict[int, list[int]] = defaultdict(list)
    for pid, (parent, _) in table.items():
        children[parent].append(pid)
    found: set[int] = set()
    todo = list(roots)
    while todo:
        pid = todo.pop()
        if pid in table and pid not in found:
            found.add(pid)
            todo += children[pid]
    return found


def _rss_mb(pids: Iterable[int]) -> float:
    total = 0
    for pid in pids:
        with contextlib.suppress(OSError, ValueError, IndexError):
            total += int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    return total * os.sysconf("SC_PAGE_SIZE") / 1e6


def _host_ticks() -> tuple[int, int]:
    """``(busy, all)`` CPU ticks of the machine; waiting for a disk is not busy."""
    values = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
    return sum(values) - values[3] - values[4], sum(values)


def _pressure() -> dict[str, int]:
    """Microseconds in which some task waited, by resource (Linux PSI)."""
    found = {}
    for name in ("cpu", "io", "memory"):
        with contextlib.suppress(OSError, ValueError, IndexError):
            found[name] = int(
                Path(f"/proc/pressure/{name}").read_text().split("\n")[0].rsplit("=")[-1]
            )
    return found


class Watch:
    """CPU and peak memory by process group, over one window."""

    def __init__(self, groups: dict[str, list[int]]) -> None:
        self.groups = groups
        self.peak: dict[str, float] = dict.fromkeys(groups, 0.0)
        self._end = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _ticks(self) -> dict[str, dict[int, int]]:
        table = _stats()
        trees = {name: _tree(table, roots) for name, roots in self.groups.items()}
        # The clients' tree holds the servers this process started; they are not clients.
        servers = set().union(*(t for n, t in trees.items() if n != "clients"))
        trees["clients"] -= servers
        return {name: {pid: table[pid][1] for pid in tree} for name, tree in trees.items()}

    def _sample(self) -> None:
        while not self._end.wait(1.0):
            for name, ticks in self._ticks().items():
                self.peak[name] = max(self.peak[name], _rss_mb(ticks))

    def __enter__(self) -> Watch:
        self.begun, self.host, self.waits = time.monotonic(), _host_ticks(), _pressure()
        self.before = self._ticks()
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        seconds = time.monotonic() - self.begun
        self._end.set()
        self._thread.join()
        after, host, waits = self._ticks(), _host_ticks(), _pressure()
        hertz = os.sysconf("SC_CLK_TCK")
        self.result: dict[str, Any] = {
            "host_cpu_percent": round(
                100 * (host[0] - self.host[0]) / max(1, host[1] - self.host[1]), 1
            ),
            "pressure_percent": {
                name: round((value - self.waits[name]) / seconds / 1e4, 1)
                for name, value in waits.items()
            },
            "groups": {
                name: {
                    "cores": round(
                        sum(t - self.before[name].get(pid, 0) for pid, t in ticks.items())
                        / hertz
                        / seconds,
                        2,
                    ),
                    "peak_rss_mb": round(max(self.peak[name], _rss_mb(ticks)), 1),
                }
                for name, ticks in after.items()
            },
        }


def machine(out: Path) -> dict[str, Any]:
    """The machine, without its name."""
    info = Path("/proc/cpuinfo").read_text()
    models = [
        line.split(":", 1)[1].strip() for line in info.splitlines() if line.startswith("model name")
    ]
    mounts = [line.split()[1:3] for line in Path("/proc/mounts").read_text().splitlines()]
    path = str(out.resolve())
    inside = [m for m in mounts if m[0] == "/" or path == m[0] or path.startswith(m[0] + "/")]
    return {
        "cpu": models[0] if models else platform.machine(),
        "cpus": len(os.sched_getaffinity(0)),
        "memory_gb": round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1e9, 1),
        "kernel": platform.release(),
        "python": platform.python_version(),
        "filesystem": max(inside, key=lambda m: len(m[0]))[1],
        "load_average_at_start": [round(v, 1) for v in os.getloadavg()],
    }


def sizes(root: Path) -> dict[str, dict[str, int]]:
    """Files and bytes below each directory of *root*, and of every database file."""
    found: dict[str, dict[str, int]] = {}
    for folder, _, files in os.walk(root):
        where = Path(folder).relative_to(root)
        for name in files:
            try:
                size = os.stat(os.path.join(folder, name)).st_size
            except OSError:
                continue
            keys = ["/".join(where.parts[:2]) or "."]
            if ".db" in name:
                keys.append((where / name).as_posix())
            for key in keys:
                entry = found.setdefault(key, {"files": 0, "bytes": 0})
                entry["files"] += 1
                entry["bytes"] += size
    return dict(sorted(found.items()))


# ------------------------------------------------------------------------ the steps


def read_ops(paths: Iterable[Path]) -> Iterator[tuple[str, Op]]:
    """``(lane, operation)`` of every client file (``<lane>.<client>.<window>.jsonl``)."""
    for path in paths:
        lane = path.name.split(".", 1)[0]
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                yield lane, json.loads(line)


#: The operations a lane is timed by; the others test what is refused.
_TIMED_OUT = frozenset({"resend", "malformed", "wrong-token", "lost-answer"})


def summarise(ops: Sequence[Op], start: float, seconds: float) -> dict[str, Any]:
    """One lane in one window: work done per second, times and everything not answered OK."""
    timed = [op for op in ops if op["kind"] not in _TIMED_OUT]
    good = [op for op in timed if op["outcome"] == "ok"]
    inside = [op for op in good if op["at"] + op["ms"] / 1000 <= start + seconds]
    by_kind: dict[str, list[float]] = defaultdict(list)
    for op in good:
        by_kind[op["kind"]].append(op["ms"])

    def times(values: Iterable[float]) -> dict[str, Any]:
        ordered = sorted(values)
        return {"n": len(ordered)} | {f"p{p}_ms": _percentile(ordered, p) for p in (50, 95, 99)}

    outcomes = Counter(op["outcome"].split(":")[0] for op in ops)
    return {
        "attempted": len(ops),
        "per_second": round(len(inside) / seconds, 2),
        **times(op["ms"] for op in good),
        "by_kind": {kind: times(values) for kind, values in sorted(by_kind.items())},
        "refused_as_expected": sum(
            1 for op in ops if op["kind"] in ("malformed", "wrong-token") and op["outcome"] == "ok"
        ),
        "busy": outcomes["busy"],
        "dropped": outcomes["dropped"],
        "errors": outcomes["error"] + outcomes["unknown"],
        "wrong": outcomes["wrong"],
        "not_ok": dict(Counter(op["outcome"] for op in ops if op["outcome"] != "ok")),
    }


def exposures(ops: Iterable[Op]) -> list[Op]:
    """The operations that were given what they must be refused."""
    return [
        op for op in ops if op["kind"] in GUARDED and op["outcome"].startswith("wrong:")
    ]


def probe_outcomes(ops: Iterable[Op]) -> dict[str, dict[str, int]]:
    """How often each kind of ``isolation`` request had which outcome."""
    found: dict[str, Counter[str]] = {kind: Counter() for kind in PROBES}
    for op in ops:
        found[op["kind"]][op["outcome"]] += 1
    return {kind: dict(outcomes) for kind, outcomes in found.items()}


def unproven(outcomes: dict[str, dict[str, int]]) -> list[str]:
    """The kinds of *outcomes* that never got the answer they must get: nothing was shown."""
    return [
        f"{kind}: " + (", ".join(f"{n} {what}" for what, n in seen.items()) or "not tried")
        for kind, seen in outcomes.items()
        if not seen.get("ok")
    ]


def workspace_of(marker: str, count: int) -> int | None:
    """The workspace, of *count*, an ``upload`` client sent run *marker* with; None: not one."""
    parts = marker.split("-")
    if len(parts) != 4 or parts[:2] != ["wl", "upload"]:
        return None
    return int(parts[2]) % count


def by_workspace(ops: Iterable[Op], count: int) -> list[dict[str, Any]]:
    """New uploads of each workspace in one step, so that one that waits longer shows."""
    found: list[list[Op]] = [[] for _ in range(count)]
    for op in ops:
        number = workspace_of(op["marker"], count) if op["kind"] == "new" else None
        if number is not None:
            found[number].append(op)
    keep = ("attempted", "n", "p50_ms", "p95_ms", "p99_ms", "busy", "errors")
    rows = [summarise(group, 0, float("inf")) for group in found]
    return [{key: row[key] for key in keep} for row in rows]


def merge(windows: Sequence[dict[str, Any]], ops: Sequence[Op]) -> dict[str, Any]:
    """The windows of one step as one: the median rate with its range, all the times."""
    rates = [w["per_second"] for w in windows]
    whole = summarise(ops, 0, float("inf"))
    return whole | {
        "per_second": round(statistics.median(rates), 2),
        "per_second_range": [min(rates), max(rates)],
    }


#: What makes a lane give, most telling first.
SIGNALS = ("wrong answers", "errors", "turned away", "dropped", "behind its rate", "no gain")


def gives(
    now: dict[str, Any],
    before: dict[str, Any] | None,
    min_gain: float,
    offered: float | None = None,
) -> list[tuple[str, str]]:
    """Why a lane gave at this step, compared with the step *before*: ``(signal, detail)``."""
    found = [
        (signal, f"{now[key]} of {now['attempted']}")
        for signal, key in (
            ("wrong answers", "wrong"),
            ("errors", "errors"),
            ("turned away", "busy"),
            ("dropped", "dropped"),
        )
        if now[key]
    ]
    rate = now["per_second"]
    if offered is not None:
        if rate < 0.9 * offered:
            found.append(("behind its rate", f"{rate}/s of {offered:g}/s offered"))
    elif before is not None and rate < before["per_second"] * (1 + min_gain):
        found.append(("no gain", f"{before['per_second']}/s to {rate}/s"))
    return found


def first_bottleneck(steps: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The first step at which a lane gave, with all lanes that did; the most telling first."""
    for step in steps:
        if step["gave"]:
            order = sorted(
                (
                    (SIGNALS.index(signal), lane, signal, detail)
                    for lane, signals in step["gave"].items()
                    for signal, detail in signals
                )
            )
            _, lane, signal, detail = order[0]
            use = step["host"]
            return {
                "clients_per_lane": step["clients"],
                "lane": lane,
                "signal": signal,
                "detail": detail,
                "also": [f"{ln}: {sg} ({dt})" for _, ln, sg, dt in order[1:]],
                "host_cpu_percent": use["host_cpu_percent"],
                "pressure_percent": use["pressure_percent"],
                "cores": {name: group["cores"] for name, group in use["groups"].items()},
            }
    return None


class Bench:
    """The steps of one run over one set of lanes."""

    def __init__(self, out: Path, args: argparse.Namespace, services: Services) -> None:
        self.out, self.args, self.services = out, args, services
        self.steps: list[dict[str, Any]] = []
        self.free_at_start = shutil.disk_usage(out).free
        self.stopped = ""
        (out / "ops").mkdir()

    def _spec(self, lane: str, number: int) -> tuple[dict[str, Any], dict[str, str]]:
        services = self.services
        on_server = lane in SERVER_LANES or lane == ISOLATION
        home = services.server_home if on_server else services.serve_home
        spec: dict[str, Any] = {
            "lane": lane,
            "number": number,
            "seed": self.args.seed,
            "out": str(self.out),
            "port": services.server_port if on_server else services.serve_port,
            "token": services.server_token if on_server else services.serve_token,
            "capsules": str(home / "capsules"),
        }
        if lane == "spool":
            spec |= {"spool": str(services.spool(number)), "rate": self.args.spool_rate}
        if lane in ("upload", ISOLATION):
            spec["template"] = str(self.out / "template")
            if services.workspaces:
                own = number % len(services.workspaces)
                spec["token"] = services.workspaces[own][2]
        if lane == ISOLATION:
            spec |= {
                "rate": ISOLATION_RATE,
                "workspace": own,
                "workspaces": [(slug, ws_id) for slug, ws_id, _ in services.workspaces],
            }
        return spec, clean_env(home)

    def _window(
        self, pool: ThreadClients | ProcessClients, clients: int, name: str, seconds: float
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[Op]], dict[str, Any]]:
        def path(spec: dict[str, Any]) -> Path:
            return self.out / "ops" / f"{spec['lane']}.{spec['number']}.{name}.jsonl"

        groups = {n: [pid] for n, pid in self.services.roots().items()}
        groups["clients"] = [os.getpid()]
        start = time.time() + 0.5
        before = self.services.stream_messages() if self.services.nats_url else None
        with Watch(groups) as watch:
            pool.run(start, seconds, path)
        ops: dict[str, list[Op]] = defaultdict(list)
        for lane, op in read_ops(sorted((self.out / "ops").glob(f"*.{name}.jsonl"))):
            ops[lane].append(op)
        host = watch.result | {
            "disk_used_bytes": self.free_at_start - shutil.disk_usage(self.out).free
        }
        if before is not None and (after := self.services.stream_messages()) is not None:
            host["spool_drained_per_second"] = round((after - before) / seconds, 1)
        return {lane: summarise(o, start, seconds) for lane, o in ops.items()}, ops, host

    def run(self, lanes: Sequence[str]) -> None:
        """Raise the clients of *lanes* step by step; one more step after something gave."""
        args = self.args
        pool: ThreadClients | ProcessClients = (
            ThreadClients() if args.smoke else ProcessClients(self.out / "logs/clients.log")
        )
        before: dict[str, dict[str, Any]] = {}
        have = after_knee = 0
        try:
            for clients in args.levels:
                for number in range(have, clients):
                    for lane in lanes:
                        spec, env = self._spec(lane, number)
                        pool.add(spec, env)
                pool.ready()
                if not have:  # connections, imports, tables: checked later, not timed
                    self._window(pool, clients, f"warm-{lanes[0]}", args.seconds / 2)
                have = clients
                windows: dict[str, list[dict[str, Any]]] = defaultdict(list)
                every: dict[str, list[Op]] = defaultdict(list)
                hosts = []
                for repeat in range(args.repeats):
                    result, ops, host = self._window(
                        pool, clients, f"c{clients}r{repeat}", args.seconds
                    )
                    hosts.append(host)
                    for lane in lanes:
                        windows[lane].append(result.get(lane) or summarise([], 0, 1))
                        every[lane] += ops.get(lane, [])
                now = {lane: merge(windows[lane], every[lane]) for lane in lanes}
                gave = {}
                for lane in lanes:
                    paces = {"spool": args.spool_rate, ISOLATION: ISOLATION_RATE}
                    offered = paces[lane] * clients if lane in paces else None
                    if why := gives(now[lane], before.get(lane), args.min_gain, offered):
                        gave[lane] = why
                self.steps.append(
                    {
                        "clients": clients,
                        "lanes": now,
                        "host": hosts[-1],
                        "hosts": hosts,
                        "gave": gave,
                    }
                )
                if (count := len(self.services.workspaces)) and "upload" in lanes:
                    self.steps[-1]["workspaces"] = by_workspace(every["upload"], count)
                print_step(self.steps[-1])
                if any(exposures(ops) for ops in every.values()):
                    self.stopped = "an answer that should have been a refusal"
                    break
                before = now
                if gave or after_knee:
                    after_knee += 1
                if after_knee > args.after:
                    self.stopped = f"{args.after} step(s) after the first lane gave"
                    break
                usage = shutil.disk_usage(self.out)
                if self.free_at_start - usage.free > args.max_bytes or usage.free < 2 << 30:
                    self.stopped = "the disk budget (--max-bytes, or under 2 GiB free)"
                    break
        finally:
            pool.stop()


# ---------------------------------------------------------------------- correctness


def inspect_capsule(path: str) -> tuple[str, str, list[str]]:
    """``(directory name, marker, problems)`` of one stored run, read from the disk."""
    import yaml

    from novafabric._bounded_yaml import safe_load

    capsule = Path(path)
    problems: list[str] = []
    try:
        manifest = safe_load((capsule / "capsule.yaml").read_bytes())
        mode = manifest.get("capture_mode")
        for name, entry in manifest["evidence_digests"].items():
            if _sha256_file(capsule / name) != entry["sha256"]:
                problems.append(f"{name} differs from its digest")
        kind, planned = ("model-calls", SPANS) if mode == "otel-import" else ("tool-calls", TOOLS)
        lines = (capsule / f"{kind}.jsonl").read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        if len(records) != planned:
            problems.append(f"{len(records)} of {planned} {kind}")
        if manifest["run_id"] != capsule.name:
            problems.append("another run_id than its directory")
        if capsule.name.startswith("wl-"):
            marker = capsule.name
        elif mode == "otel-import":
            markers = {record["gen_ai.request.model"] for record in records}
            marker = markers.pop() if len(markers) == 1 else ""
        else:
            marker = manifest["command"][0].rsplit("@", 1)[1]
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        yaml.YAMLError,
    ) as exc:
        return capsule.name, "", [*problems, f"unreadable: {type(exc).__name__}"]
    return capsule.name, marker, problems


def compare(
    ops: Iterable[tuple[str, Op]], stored: Iterable[tuple[str, str, list[str]]]
) -> tuple[dict[str, list[str]], dict[str, Any], set[str]]:
    """What the clients were told against what is stored: failures, counts, accepted ids."""
    accepted: dict[str, str] = {}
    refused: set[str] = set()
    unknown: set[str] = set()
    failures: dict[str, list[str]] = defaultdict(list)
    counts: Counter[str] = Counter()
    for lane, op in ops:
        kind, outcome, marker = op["kind"], op["outcome"], op["marker"]
        counts["attempted"] += 1
        if outcome.startswith("wrong:"):
            failures["wrong answer"].append(f"{lane} {kind} {marker or op['id']}: {outcome[6:]}")
        if not marker:
            continue
        if kind in ("wrong-token", "foreign-upload"):
            (refused if outcome == "ok" else unknown).add(marker)
        elif outcome == "ok":
            if accepted.setdefault(marker, op["id"]) != op["id"]:
                failures["two ids for one run"].append(marker)
        elif outcome == "busy":
            refused.add(marker)
        else:
            unknown.add(marker)
    # A request sent again: its last word counts, and an unknown outcome stays unknown.
    unknown -= accepted.keys()
    refused -= accepted.keys() | unknown
    where: dict[str, list[str]] = defaultdict(list)
    for name, marker, problems in stored:
        failures["stored run is damaged"] += [f"{name}: {p}" for p in problems]
        if marker:
            where[marker].append(name)
    for marker, run_id in accepted.items():
        names = where.get(marker, [])
        if not names:
            failures["accepted but not stored"].append(marker)
        elif run_id and run_id not in names:
            failures["stored under another id"].append(marker)
    for marker, names in where.items():
        if len(names) > 1:
            failures["stored more than once"].append(f"{marker}: {len(names)}")
        if marker in refused:
            failures["refused but stored"].append(marker)
        elif marker not in accepted and marker not in unknown:
            failures["stored but never sent"].append(marker)
    counts.update(
        accepted=len(accepted),
        refused=len(refused),
        unknown_outcome=len(unknown),
        unknown_outcome_stored=sum(1 for m in unknown if m in where),
        stored=sum(len(names) for names in where.values()),
    )
    ids = {where[m][0] for m in accepted if m in where}
    return {k: v for k, v in failures.items() if v}, dict(counts), ids


def compare_usage(
    stored: Iterable[str], slugs: Sequence[str], shown: dict[str, int]
) -> tuple[list[str], dict[str, int]]:
    """Uploads stored for each workspace against those it was metered for: differences, counts."""
    count = Counter(workspace_of(run, len(slugs)) for run in stored)
    expected = {slug: count[number] for number, slug in enumerate(slugs)}
    differ = [
        f"{slug}: {shown.get(slug, 0)} metered, {expected.get(slug, 0)} stored"
        for slug in sorted(expected.keys() | shown.keys())
        if shown.get(slug, 0) != expected.get(slug, 0)
    ]
    return differ, expected


def capsule_dirs(root: Path) -> tuple[list[str], int]:
    """The published runs below *root*, and the number of other directories (staging, locks)."""
    dirs = [e for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    runs = [
        e.path
        for e in dirs
        if not e.name.startswith(".") and os.path.exists(e.path + "/capsule.yaml")
    ]
    return sorted(runs), len(dirs) - len(runs)


def listed_ids(port: int, token: str, path: str, rows: str) -> set[str]:
    """Every run id of a paged list."""
    client, found = Http(port, token), set()
    cursor, seen = "", set()
    while True:
        status, page = client.request(
            "GET", f"{path}?limit=500" + (f"&cursor={cursor}" if cursor else "")
        )
        if status != 200:
            raise BenchError(f"GET {path} answered {status}")
        found |= {row["run_id"] for row in page[rows]}
        cursor = page.get("next_cursor") or ""
        if not cursor:
            client.close()
            return found
        if cursor in seen:
            raise BenchError(f"GET {path} gave the same next_cursor twice")
        seen.add(cursor)


def check_index(ids: set[str], read: Callable[[], set[str]], seconds: float) -> dict[str, Any]:
    """Wait up to *seconds* until every id of *ids* is listed."""
    begun = time.monotonic()
    while True:
        missing = ids - read()
        waited = round(time.monotonic() - begun, 1)
        if not missing or waited > seconds:
            return {
                "runs": len(ids),
                "missing": len(missing),
                "seconds": waited,
                "examples": sorted(missing)[:MAX_LISTED],
            }
        time.sleep(0.5)


def compare_spool(
    ops: Iterable[tuple[str, Op]], events: Iterable[dict[str, Any]]
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """The events written against the *events* found where they went."""
    told = {op["marker"]: op["outcome"] for lane, op in ops if lane == "spool"}
    ids: dict[str, set[str]] = defaultdict(set)
    copies = 0
    for event in events:
        copies += 1
        ids[event["payload"]["marker"]].add(event["event_id"])
    failures = {
        "written but not stored": [m for m, o in told.items() if o == "ok" and m not in ids],
        "stored more than once": [m for m, found in ids.items() if len(found) > 1],
        "dropped but stored": [m for m, o in told.items() if o == "dropped" and m in ids],
        "stored but never written": [m for m in ids if m not in told],
    }
    counts = {
        "written": sum(1 for o in told.values() if o == "ok"),
        "dropped": sum(1 for o in told.values() if o == "dropped"),
        "stored": len(ids),
        "redelivered_copies": copies - sum(len(found) for found in ids.values()),
    }
    return {k: v for k, v in failures.items() if v}, counts


def spool_events(spools: Iterable[Path]) -> Iterator[dict[str, Any]]:
    """The events of the committed segments: a 16-byte header, then JSON."""
    for spool in spools:
        for segment in sorted(spool.glob("*.jsonl")):
            yield json.loads(segment.read_bytes()[16:])


def stream_events(url: str, ca: Path) -> list[dict[str, Any]]:
    """Every event of the destination stream."""
    import asyncio
    import ssl

    import nats

    async def read() -> list[dict[str, Any]]:
        token, _, address = url.removeprefix("tls://").partition("@")
        connection = await nats.connect(
            f"tls://{address}", token=token, tls=ssl.create_default_context(cafile=str(ca))
        )
        try:
            jetstream = connection.jetstream()
            total = (await jetstream.stream_info(STREAM)).state.messages
            subscription = await jetstream.pull_subscribe("", stream=STREAM)
            found: list[dict[str, Any]] = []
            while len(found) < total:
                for message in await subscription.fetch(min(500, total - len(found)), timeout=30):
                    found.append(json.loads(message.data))
                    await message.ack()
            return found
        finally:
            await connection.close()

    return asyncio.run(read())


def postgres_rows(dsn: str) -> dict[str, int]:
    """Rows of every table that has any."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(dsn) as connection:
        tables = connection.execute(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname NOT IN ('pg_catalog', 'information_schema') ORDER BY 1, 2"
        ).fetchall()
        rows = {}
        for schema, table in tables:
            query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
            row = connection.execute(query).fetchone()
            if row and row[0]:
                rows[f"{schema}.{table}"] = int(row[0])
    return rows


#: The lanes whose checks compare what was written with what is stored.
WRITING_LANES = ("capture", "otlp", "spool", "upload")


def silent_lanes(ops: Iterable[tuple[str, Op]], lanes: Iterable[str]) -> list[str]:
    """The writing lanes of *lanes* that had not one write accepted.

    Their checks compare nothing with nothing, so their passing says nothing.
    """
    accepted = {lane for lane, op in ops if op["outcome"] == "ok"}
    return [lane for lane in lanes if lane in WRITING_LANES and lane not in accepted]


class Correctness:
    """The checks after the load; ``failures`` is empty when all passed."""

    def __init__(self, out: Path, args: argparse.Namespace, services: Services) -> None:
        self.out, self.args, self.services = out, args, services
        self.failures: dict[str, list[str]] = {}
        self.counts: dict[str, Any] = {}

    def _ops(self, lanes: Iterable[str]) -> Iterator[tuple[str, Op]]:
        for lane in lanes:
            yield from read_ops(sorted((self.out / "ops").glob(f"{lane}.*.jsonl")))

    def _add(self, where: str, failures: dict[str, list[str]]) -> None:
        self.failures |= {f"{where}: {what}": found for what, found in failures.items() if found}

    def _require_writes(self, where: str, lanes: Sequence[str]) -> None:
        self._add(where, {"no write was accepted": silent_lanes(self._ops(lanes), lanes)})

    def _stored(self, root: Path) -> tuple[list[tuple[str, str, list[str]]], int]:
        runs, other = capsule_dirs(root)
        processes = 1 if self.args.smoke else min(16, len(os.sched_getaffinity(0)))
        if processes == 1:
            return [inspect_capsule(run) for run in runs], other
        with ProcessPoolExecutor(processes) as pool:
            return list(pool.map(inspect_capsule, runs, chunksize=64)), other

    def serve(self) -> None:
        services = self.services
        stored, other = self._stored(services.serve_home / "capsules")
        failures, counts, ids = compare(
            self._ops(("capture", "otlp", "lineage", "dashboard")), stored
        )
        self._add("nova serve", failures)
        self._require_writes("nova serve", ("capture", "otlp"))
        index = check_index(
            ids,
            lambda: listed_ids(services.serve_port, services.serve_token, "/api/runs", "runs"),
            self.args.index_wait,
        )
        self._add("nova serve", {"stored but not in the run list": index["examples"]})
        edges = _store_edges(services.serve_home / "registry.db")
        captured = [name for name, marker, _ in stored if marker.startswith("wl-capture-")]
        self._add(
            "nova serve",
            {
                "captured run without its one lineage edge": [
                    n for n in captured if len(edges.get(n, ())) != 1
                ]
            },
        )
        self.counts["nova serve"] = counts | {
            "unfinished_directories": other,
            "index": index,
            "lineage_edges": sum(map(len, edges.values())),
        }

    def server(self) -> None:
        services = self.services
        root = services.server_home / "capsules"
        stored, other = self._stored(root)
        failures, counts, ids = compare(self._ops((*SERVER_LANES, ISOLATION)), stored)
        self._add("nova server", failures)
        self._require_writes("nova server", ("upload",))
        # The archive's own bytes, not only the digests the manifest names.
        template = self.out / "template"
        manifest = (template / "capsule.yaml").read_text(encoding="utf-8")
        sent = {
            p.relative_to(template).as_posix(): p.read_bytes()
            for p in template.rglob("*")
            if p.is_file() and p.name != "capsule.yaml"
        }
        differ = [
            run
            for run in ids
            if (root / run / "capsule.yaml").read_bytes() != upload_manifest(manifest, run)
            or any((root / run / name).read_bytes() != data for name, data in sent.items())
        ]
        index = check_index(
            ids,
            lambda: listed_ids(
                services.server_port, services.server_token, "/v0/capsules", "items"
            ),
            self.args.index_wait,
        )
        self._add(
            "nova server",
            {
                "stored bytes differ from those sent": differ,
                "stored but not in the run list": index["examples"],
            },
        )
        self.counts["nova server"] = counts | {"unfinished_directories": other, "index": index}
        if services.workspaces:
            self.workspaces(sorted(name for name, _, _ in stored))
        if services.dsn:
            self.counts["nova server"]["postgres_rows"] = postgres_rows(services.dsn)

    def workspaces(self, stored: Sequence[str]) -> None:
        """Metering, and every key against a run that is really there, now that all is quiet."""
        services = self.services
        slugs = [slug for slug, _, _ in services.workspaces]
        admin = Http(services.server_port, services.server_token)
        status, answer = admin.request("GET", "/v0/usage?limit=500")
        admin.close()
        if status != 200:
            raise BenchError(f"GET /v0/usage answered {status}")
        differ, expected = compare_usage(stored, slugs, usage_shown(answer))
        given: list[str] = []
        asked = 0
        for own, (slug, _, key) in enumerate(services.workspaces):
            http_ = Http(services.server_port, key)
            answers = [own_usage(*http_.request("GET", "/v0/usage"), slug)]
            for other in range(len(slugs)):
                run = next((r for r in stored if workspace_of(r, len(slugs)) == other), None)
                if other != own and run is not None:
                    asked += 1
                    answers.append(bound_refusal(*http_.request("GET", f"/v0/capsules/{run}")))
            http_.close()
            given += [f"{slug}: {outcome}" for outcome in answers if outcome != "ok"]
        probes = probe_outcomes(op for _, op in self._ops((ISOLATION,)))
        self._add(
            "workspaces",
            {
                "metered uploads differ from those stored": differ,
                "a key was not held to its workspace": given,
                "a probe that never got the answer it must get": unproven(probes),
            },
        )
        self.counts["workspaces"] = {
            "stored_and_metered": expected,
            "probes": probes,
            "stored_runs_asked_for_with_another_key": asked,
        }

    def spool(self) -> None:
        services = self.services
        if services.nats_url:
            seconds = services.drain()
            events: Iterable[dict[str, Any]] = stream_events(
                services.nats_url, self.out / "nats/hub.crt"
            )
        else:
            seconds, events = 0.0, spool_events(services.spools)
        failures, counts = compare_spool(self._ops(("spool",)), events)
        self._add("spool", failures)
        self._require_writes("spool", ("spool",))
        self.counts["spool"] = counts | {
            "stored_in": "the NATS stream"
            if services.nats_url
            else "the spool directory (not drained)",
            "final_drain_seconds": round(seconds, 1),
        }


# --------------------------------------------------------------------------- output


def print_step(step: dict[str, Any]) -> None:
    print(f"\n{step['clients']} client(s) per lane")
    print(
        f"  {'lane':<13}{'per s':>9}{'range':>16}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}"
        f"{'busy':>6}{'err':>5}{'drop':>6}  gave"
    )
    for lane, row in step["lanes"].items():
        low, high = row["per_second_range"]
        cells = "".join(
            f"{row[k] if row[k] is not None else '-':>9}" if row[k] is None else f"{row[k]:>9.1f}"
            for k in ("p50_ms", "p95_ms", "p99_ms")
        )
        why = "; ".join(f"{signal} ({detail})" for signal, detail in step["gave"].get(lane, ()))
        print(
            f"  {lane:<13}{row['per_second']:>9.1f}{f'{low:.1f}-{high:.1f}':>16}{cells}"
            f"{row['busy']:>6}{row['errors']:>5}{row['dropped']:>6}  {why}"
        )
    if spaces := step.get("workspaces"):
        cells = ", ".join(f"{n}: {w['n']} / {w['p95_ms'] or '-'}" for n, w in enumerate(spaces))
        print(f"  uploads / p95 ms by workspace: {cells}")
    host = step["host"]
    groups = ", ".join(
        f"{n} {g['cores']} cores {g['peak_rss_mb']:.0f} MB" for n, g in host["groups"].items()
    )
    print(
        f"  host CPU {host['host_cpu_percent']}%, waiting {host['pressure_percent']}; {groups}",
        flush=True,
    )


def print_end(report: dict[str, Any]) -> None:
    first, box = report["first_bottleneck"], report["machine"]
    print()
    if report["config"]["smoke"]:
        print("Smoke run: it shows that the script and its checks work; its rates measure nothing.")
    if first:
        cores = ", ".join(f"{name} {value}" for name, value in first["cores"].items())
        print(
            f"First to give: {first['lane']} at {first['clients_per_lane']} client(s) per lane: "
            f"{first['signal']} ({first['detail']})."
        )
        print(f"  Seen then: host CPU {first['host_cpu_percent']}%, cores used: {cores}.")
        for other in first["also"]:
            print(f"  Also at that step: {other}")
    else:
        print(f"Nothing gave up to {report['steps'][-1]['clients']} client(s) per lane.")
    for where, counts in report["correctness"]["counts"].items():
        print(f"{where}: {json.dumps(counts)}")
    for what, found in report["correctness"]["failures"].items():
        print(f"FAILED {what}: {found['count']}, e.g. {found['examples'][:3]}")
    for what, why in report["not_run"].items():
        print(f"NOT_RUN {what}: {why}")
    print(f"Correctness: {report['correctness']['verdict']}")
    print(
        f"Machine: {box['cpu']}, {box['cpus']} CPUs, {box['memory_gb']} GB, {box['filesystem']}, "
        f"Linux {box['kernel']}; the clients ran on it too."
    )


def make_template(out: Path) -> None:
    """One real captured run, which the ``upload`` clients send under new ids."""
    store = out / "template-store"
    store.mkdir()
    spec = {"lane": "template", "number": 0, "seed": 0, "out": str(out), "capsules": str(store)}
    (op,) = CaptureClient(spec).step()
    runs, _ = capsule_dirs(store)
    if op["outcome"] != "ok" or len(runs) != 1:
        raise BenchError(f"the template run was not captured: {op['outcome']}")
    shutil.copytree(runs[0], out / "template")


def measure(args: argparse.Namespace) -> dict[str, Any]:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise BenchError(f"{out} is not empty")
    began = time.time()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began))
    services = Services(out, args)
    # This process captures too (the template; every client of a smoke run): same isolation.
    env = clean_env(services.serve_home)
    os.environ.clear()
    os.environ.update(env)
    bench, checks = Bench(out, args, services), Correctness(out, args, services)
    box = machine(out)
    server_lanes = (*SERVER_LANES, ISOLATION) if args.workspaces else SERVER_LANES
    try:
        make_template(out)
        if args.no_drain:
            services.not_run["spool-drain"] = "--no-drain: no NATS and no forwarder"
        else:
            services.start_drain()
        services.start_serve()
        if args.smoke:  # one server at a time: two processes with this one
            bench.run(SERVE_LANES)
            checks.spool()
            checks.serve()
            services.stop("nova-serve")
            services.start_server()
            bench.run(server_lanes)
        else:
            services.start_server()
            bench.run((*SERVE_LANES, *server_lanes))
            checks.spool()
            checks.serve()
        checks.server()
        report: dict[str, Any] = {
            "schema": SCHEMA,
            "started_at": started,
            "seconds": 0.0,
            "commit": _git_sha(),
            "versions": {
                "novafabric": _nova_version(),
                "postgres": POSTGRES_IMAGE if services.dsn else None,
                "nats": NATS_IMAGE if services.nats_url else None,
            },
            "machine": box,
            "config": {k: v for k, v in vars(args).items() if k not in ("out", "client")}
            | {
                "spans_per_trace": SPANS,
                "tool_calls_per_run": TOOLS,
                "assets": ASSETS,
                "request_timeout_s": REQUEST_TIMEOUT_S,
                "loop": "closed: a client waits for its answer, "
                "so the times leave out the wait of a request that was not sent",
            },
            "first_bottleneck": first_bottleneck(bench.steps),
            "stopped_by": bench.stopped or "the last level",
            "steps": bench.steps,
            "correctness": {
                "verdict": "FAIL" if checks.failures else "PASS",
                "failures": {
                    what: {"count": len(found), "examples": found[:MAX_LISTED]}
                    for what, found in checks.failures.items()
                },
                "counts": checks.counts,
            },
            "sizes": sizes(out),
            "not_run": services.not_run
            | ({"postgres": "--backend sqlite"} if args.backend == "sqlite" else {}),
            "not_covered": NOT_COVERED
            | (NOT_COVERED_WORKSPACES if args.workspaces else {}),
        }
    finally:
        # The secrets of the run go first: the containers have read them, and ``stop`` can fail.
        for name in ("postgres.env", "nats/nats.conf", "nats/hub.key"):
            (out / name).unlink(missing_ok=True)
        services.stop()
    report["artifacts"] = {
        p.relative_to(out).as_posix(): _sha256_file(p)
        for folder in ("ops", "logs", "template")
        for p in sorted((out / folder).rglob("*"))
        if p.is_file()
    }
    report["seconds"] = round(time.time() - began, 1)
    return report


@contextlib.contextmanager
def ended_by_signals() -> Iterator[None]:
    """Let ``kill`` and a closed terminal end the run as Ctrl-C does: with its clean-up."""

    def end(number: int, _: Any) -> None:
        for other in before:  # a second one must not cut the clean-up short
            signal.signal(other, signal.SIG_IGN)
        raise SystemExit(128 + number)

    # What is ignored stays so: ``nohup`` ignores SIGHUP for a run that outlives its terminal.
    before = {
        number: handler
        for number in (signal.SIGTERM, signal.SIGHUP)
        if (handler := signal.getsignal(number)) != signal.SIG_IGN
    }
    for number in before:
        signal.signal(number, end)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _levels(text: str) -> list[int]:
    levels = [int(part) for part in text.split(",")]
    if not levels or levels[0] < 1 or levels != sorted(set(levels)) or levels[-1] > 256:
        raise argparse.ArgumentTypeError("rising numbers from 1 to 256, e.g. 1,2,4")
    return levels


def _number(kind: Callable[[str], Any], low: float, high: float) -> Callable[[str], Any]:
    def number(text: str) -> Any:
        value = kind(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low:g} to {high:g}")
        return value

    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, help="an empty or new directory for everything")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="small and under a minute: two processes, no container, SQLite; proves "
        "that the script and the checks work, measures nothing",
    )
    parser.add_argument(
        "--levels",
        type=_levels,
        default=[1, 2, 4, 8, 16, 32, 64],
        help="clients per lane, step by step (default 1,2,4,8,16,32,64)",
    )
    parser.add_argument(
        "--seconds", type=_number(float, 1, 600), default=20.0, help="one window (default 20)"
    )
    parser.add_argument(
        "--repeats", type=_number(int, 1, 20), default=3, help="windows per step (default 3)"
    )
    parser.add_argument(
        "--after",
        type=_number(int, 0, 10),
        default=1,
        help="steps to go on after a lane gave (default 1)",
    )
    parser.add_argument(
        "--min-gain",
        type=_number(float, 0, 1),
        default=0.1,
        help="a lane gives when more clients do not get this share more done (default 0.1)",
    )
    parser.add_argument(
        "--spool-rate",
        type=_number(float, 1, 10_000),
        default=100.0,
        help="events per second and spool client (default 100)",
    )
    parser.add_argument(
        "--backend",
        choices=("postgres", "sqlite"),
        default="postgres",
        help="of nova server (default postgres, in a container)",
    )
    parser.add_argument(
        "--workers",
        type=_number(int, 1, 64),
        default=4,
        help="nova server processes, with postgres only (default 4)",
    )
    parser.add_argument(
        "--workspaces",
        type=_number(int, 2, 64),
        default=0,
        help="upload as this many workspaces of nova server, each with its own key, and "
        "check that they stay apart (2 to 64; default: one credential, no workspaces)",
    )
    parser.add_argument(
        "--no-drain", action="store_true", help="write the spool without NATS and the forwarder"
    )
    parser.add_argument(
        "--index-wait",
        type=_number(float, 0, 600),
        default=60.0,
        help="seconds a stored run may take to be listed (default 60)",
    )
    parser.add_argument(
        "--max-bytes",
        type=_number(int, 1 << 20, 1 << 42),
        default=100 << 30,
        help="stop the steps when the disk use grew by this much (default 100 GiB)",
    )
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--client", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.client:
        client_main()
        return 0
    if args.out is None:
        parser.error("--out is required")
    if args.smoke:
        args.levels, args.seconds, args.repeats = [1, 2], 2.0, 1
        args.backend, args.workers, args.no_drain, args.index_wait = "sqlite", 1, True, 15.0
    args.out = args.out.resolve()
    try:
        with ended_by_signals():
            report = measure(args)
    except (BenchError, OSError, subprocess.SubprocessError) as exc:
        print(f"not completed: {exc}", file=sys.stderr)
        return 3
    (args.out / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print_end(report)
    print(f"Report: {args.out / 'report.json'}")
    return 0 if report["correctness"]["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
