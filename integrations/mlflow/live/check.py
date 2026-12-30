#!/usr/bin/env python3
"""Check the MLflow functions against a real MLflow tracking server.

Prints ``PASS`` or ``FAIL`` per check and exits 1 on any ``FAIL``. It installs a
pinned MLflow and NovaFabric in a throwaway virtual environment, starts the server
on loopback with a SQLite store in the work folder, uses synthetic runs only and
reads the results back through MLflow's REST API.

The servers are stopped at the end. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
# Synthetic and not specific to Langfuse: one model call and one tool call, or two that fail.
AGENT = REPO / "integrations" / "langfuse" / "live" / "agent.py"
# Makes one trace with MLflow's own tracing: a chain, a retriever, a model call, a tool call.
TRACER = REPO / "tests" / "fixtures" / "otlp" / "mlflow" / "generate.py"
# Two refund agents with a bug, each with its fix and the expectation it breaks.
TO_FIX = REPO / "examples" / "mlflow-trace-to-fix"

MLFLOW_VERSION = "3.19.0"
OPENAI_VERSION = "3.76.1"
EXPORTER_VERSION = "1.46.2"  # what MLflow needs to export over OTLP/HTTP
MODEL = "nova-live-model-2026"  # what the stand-in model says it is
TOKENS = (120, 30)
START_TIMEOUT_S = 180
TELEMETRY_OFF = {"MLFLOW_DISABLE_TELEMETRY": "true", "DO_NOT_TRACK": "true"}

# Made up, and in two pieces so that no secret scanner reports this file.
FAKE_TOKEN = "sk-" + "ant-" + "A1b2C3d4" * 5
CONTENT = {
    "NOVA_LIVE_PROMPT": f"PROMPT-MUST-STAY-LOCAL {FAKE_TOKEN}",
    "NOVA_LIVE_ARGUMENT": f"ARGUMENT-MUST-STAY-LOCAL {FAKE_TOKEN}",
    "NOVA_LIVE_RESULT": f"RESULT-MUST-STAY-LOCAL {FAKE_TOKEN}",
}
COMPLETION = f"COMPLETION-MUST-STAY-LOCAL {FAKE_TOKEN}"
SLURM = {"SLURM_JOB_ID": "424242", "SLURM_JOB_PARTITION": "PARTITION-MUST-STAY-LOCAL"}
#: Made by the check in MLflow itself, for the way back into a capsule.
REVIEW = {"reviewer": "REVIEWER-NAME", "text": "REVIEW-TEXT", "why": "REVIEW-RATIONALE"}

CHECKS: list[tuple[str, str, Callable[[Live], None]]] = []


def check(name: str, text: str) -> Callable[[Callable[[Live], None]], Callable[[Live], None]]:
    def add(function: Callable[[Live], None]) -> Callable[[Live], None]:
        CHECKS.append((name, text, function))
        return function

    return add


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        raise AssertionError(f"{what}: expected {wanted!r}, got {actual!r}")


# -- small servers on loopback ---------------------------------------------------


class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def read_body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("content-length", "0")))

    def answer(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        try:
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # the caller stopped waiting; its check says so
            self.close_connection = True


class ModelStandIn(_Quiet):
    """An OpenAI-style chat endpoint; the model ``nova-live-broken`` answers 500."""

    asked: list[str] = []

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        model = json.loads(self.read_body())["model"]
        self.asked.append(model)
        if model == "nova-live-broken":
            self.answer(500, json.dumps({"error": {"message": COMPLETION}}).encode())
            return
        self.answer(200, json.dumps({
            "id": "chatcmpl-live", "object": "chat.completion", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": COMPLETION}}],
            "usage": {"prompt_tokens": TOKENS[0], "completion_tokens": TOKENS[1],
                      "total_tokens": sum(TOKENS)},
        }).encode())


class Relay:
    """Passes requests on to one port, keeps them, and can lose an answer."""

    def __init__(self, port: int) -> None:
        #: ``(method and path, headers in lower case, body)`` of every request, in order.
        self.seen: list[tuple[str, dict[str, str], bytes]] = []
        #: The answer to the next POST whose path ends with this is lost.
        self.lose: str | None = None
        relay = self

        class Handler(_Quiet):
            def pass_on(self) -> None:
                body = self.read_body()
                headers = {k.lower(): v for k, v in self.headers.items()}
                relay.seen.append((f"{self.command} {self.path}", headers, body))
                upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
                headers = {k: v for k, v in headers.items() if k not in ("host", "connection")}
                try:
                    upstream.request(self.command, self.path, body or None, headers)
                    reply = upstream.getresponse()
                    answer = reply.read()
                except OSError:  # the server is down: so is this address, as far as can be
                    self.close_connection = True
                    return
                if relay.lose and self.command == "POST" and self.path.endswith(relay.lose):
                    relay.lose = None
                    self.close_connection = True
                    return
                self.answer(reply.status, answer, reply.headers.get("content-type", ""))

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = pass_on  # noqa: N815

        self.url = _serve(Handler)


class ClosedDoor(_Quiet):
    """The proxy that every process is told to use for other hosts. Nothing gets out."""

    asked: list[str] = []

    def refuse(self) -> None:
        self.asked.append(f"{self.command} {self.path}")
        self.answer(502, b"")

    do_CONNECT = do_GET = do_POST = do_PUT = refuse  # noqa: N815


class NovaDoor(ClosedDoor):
    """The same for NovaFabric's processes, which should not ask. MLflow's server does."""

    asked: list[str] = []


def _serve(handler: type[BaseHTTPRequestHandler]) -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert isinstance(port, int)
    return port


# -- processes -------------------------------------------------------------------


class Service:
    """A server in its own process group, so that stopping it stops its workers."""

    def __init__(self, argv: list[str], env: dict[str, str], log: Path, ready: str) -> None:
        self.argv, self.env, self.log, self.ready = argv, env, log, ready
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                self.argv, env=self.env, cwd=self.log.parent, stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True)
        deadline = time.monotonic() + START_TIMEOUT_S
        while True:
            try:
                with _OPENER.open(self.ready, timeout=5):
                    return
            except urllib.error.HTTPError:
                return  # it answers
            except (OSError, http.client.HTTPException):
                pass
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"{self.argv[1]} did not start; see {self.log}")
            time.sleep(0.5)

    def stop(self) -> None:
        if self.process is None:
            return
        for sent in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sent)
            except ProcessLookupError:
                break
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                continue
            time.sleep(0.5)  # the workers follow; the second signal is for those that did not
        self.process.wait(timeout=20)
        self.process = None


class Nova:
    """One process that calls NovaFabric's functions: ``nova_side.py``."""

    def __init__(self, live: Live, **env: str) -> None:
        self.errors: IO[bytes] = (live.work / "nova-side.log").open("ab")
        # MLflow's usage reporting is left as MLflow installs it, to see that no call starts it.
        ours = {k: v for k, v in live.env.items() if k not in TELEMETRY_OFF}
        ours |= {"HTTP_PROXY": live.nova_door, "HTTPS_PROXY": live.nova_door}
        self.process = subprocess.Popen(
            [live.python, str(HERE / "nova_side.py")], env={**ours, **env}, cwd=live.work,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, text=True)

    def ask(self, action: str, *arguments: object, **keywords: object) -> dict[str, Any]:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(json.dumps([action, arguments, keywords], default=str) + "\n")
        self.process.stdin.flush()
        answer = json.loads(self.process.stdout.readline() or '{"raised": "ProcessDied"}')
        assert isinstance(answer, dict)
        return answer

    def __call__(self, action: str, *arguments: object, **keywords: object) -> dict[str, Any]:
        answer = self.ask(action, *arguments, **keywords)
        if "raised" in answer:
            raise AssertionError(f"{action} raised {answer}")
        value = answer["value"]
        assert isinstance(value, dict)
        return value

    def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.errors.close()


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Live:
    """The running MLflow, NovaFabric's environment and the capsules."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.python = str(work / "venv" / "bin" / "python")
        self.nova_command = str(work / "venv" / "bin" / "nova")
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.relay = Relay(self.port)
        self.services: list[Service] = []
        self.workers: list[Nova] = []
        self.capsules: dict[str, Path] = {}
        self.sealed: dict[str, dict[str, str]] = {}
        self.unsealed = Path()
        #: The capsule that "import" made.
        self.imported: Path | None = None
        self.experiment = ""
        self.secrets: list[str] = []
        door = _serve(ClosedDoor)
        self.nova_door = _serve(NovaDoor)
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(work / "home"),
            "NOVAFABRIC_HOME": str(work / "nova-home"),
            "HTTP_PROXY": door, "HTTPS_PROXY": door, "NO_PROXY": "127.0.0.1",
            "MLFLOW_DISABLE_AGENT_HINT": "1",
            **TELEMETRY_OFF,
        }

    # -- set-up ----------------------------------------------------------------

    def install(self, nova_wheel: str | None) -> None:
        new_environment(self.work)
        # One environment, as for a user who installs both.
        install_wheel(self.work, nova_wheel or build_wheel(self.work), "[serve,otlp]",
                      f"mlflow[auth]=={MLFLOW_VERSION}", f"openai=={OPENAI_VERSION}",
                      f"opentelemetry-exporter-otlp-proto-http=={EXPORTER_VERSION}")

    def capture(self, name: str, mode: str, level: str | None, model_url: str) -> None:
        env = {**self.env, **CONTENT, **SLURM, "NOVA_LIVE_MODEL_URL": model_url,
               "HTTP_PROXY": self.nova_door, "HTTPS_PROXY": self.nova_door}
        if level:
            env["NOVA_CAPTURE_LEVEL"] = level
        root = self.work / "capsules" / name
        done = subprocess.run(
            [self.nova_command, "capture", "--output-dir", str(root), "--",
             self.python, str(AGENT), mode],
            env=env, cwd=self.work, capture_output=True, text=True, check=False, timeout=180)
        wanted = 0 if mode == "ok" else 3
        if done.returncode != wanted:
            raise RuntimeError(f"nova capture of {name} exited {done.returncode}, not {wanted}:\n"
                               f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
        (manifest,) = root.glob("*/capsule.yaml")
        self.capsules[name] = manifest.parent
        self.sealed[name] = _digests(manifest.parent)

    def start(self) -> None:
        self.mlflow = Service(
            [self.mlflow_command, "server", "--backend-store-uri",
             f"sqlite:///{self.work / 'mlflow' / 'mlflow.db'}", "--artifacts-destination",
             str(self.work / "mlflow" / "artifacts"), "--host", "127.0.0.1",
             "--port", str(self.port), "--workers", "1"],
            self.env, self.work / "mlflow" / "server.log", f"{self.url}/health")
        self.services.append(self.mlflow)
        self.mlflow.start()
        with _OPENER.open(f"{self.url}/version", timeout=30) as answer:
            expect(answer.read().decode(), MLFLOW_VERSION, "the server's version")
        self.experiment = self.api("POST", "2.0/mlflow/experiments/create",
                                   {"name": "nova-live"})["experiment_id"]
        self.nova = self.worker()

    @property
    def mlflow_command(self) -> str:
        return str(self.work / "venv" / "bin" / "mlflow")

    def worker(self, **env: str) -> Nova:
        self.workers.append(Nova(self, **env))
        return self.workers[-1]

    def stop(self) -> None:
        for worker in self.workers:
            worker.close()
        for service in self.services:
            service.stop()

    # -- MLflow's REST API -------------------------------------------------------

    def api(self, method: str, path: str, body: object = None, *, url: str | None = None,
            login: tuple[str, str] | None = None) -> Any:
        request = urllib.request.Request(f"{url or self.url}/api/{path}", method=method)
        request.add_header("Content-Type", "application/json")
        if login:
            request.add_header("Authorization", _basic(*login))
        data = None if body is None else json.dumps(body).encode()
        with _OPENER.open(request, data, timeout=60) as answer:
            return json.loads(answer.read() or b"{}")

    def new_run(self) -> str:
        """A run that MLflow's own user made and finished."""
        run_id = self.api("POST", "2.0/mlflow/runs/create",
                          {"experiment_id": self.experiment, "start_time": 1})["run"]["info"]
        self.api("POST", "2.0/mlflow/runs/update",
                 {"run_id": run_id["run_id"], "status": "FINISHED", "end_time": 2})
        return str(run_id["run_id"])

    def run(self, run_id: str) -> dict[str, Any]:
        found = self.api("GET", f"2.0/mlflow/runs/get?run_id={run_id}")["run"]
        assert isinstance(found, dict)
        return found

    def nova_tags(self, run_id: str) -> dict[str, str]:
        tags = self.run(run_id)["data"].get("tags", [])
        return {t["key"]: t["value"] for t in tags if t["key"].startswith("novafabric.")}

    def runs_of(self, capsule: str) -> list[dict[str, Any]]:
        """Every run of the experiment with this capsule's run id, deleted ones included."""
        found = self.api("POST", "2.0/mlflow/runs/search", {
            "experiment_ids": [self.experiment], "run_view_type": "ALL", "max_results": 100,
            "filter": f"tags.`novafabric.capsule.run_id` = '{self.capsules[capsule].name}'"})
        runs = found.get("runs", [])
        assert isinstance(runs, list)
        return runs

    def trace(self, trace_id: str) -> dict[str, Any]:
        found = self.api("GET", f"3.0/mlflow/traces/get?trace_id={trace_id}")["trace"]
        assert isinstance(found, dict)
        return found

    def traces(self, experiment: str | None = None, only: str = "") -> list[str]:
        found = self.api("POST", "3.0/mlflow/traces/search", {
            "max_results": 200, **({"filter": only} if only else {}),
            "locations": [{"type": "MLFLOW_EXPERIMENT", "mlflow_experiment": {
                "experiment_id": experiment or self.experiment}}]})
        return [trace["trace_id"] for trace in found.get("traces", [])]

    def assess(self, trace_id: str, name: str, value: object, source: str, who: str,
               **more: object) -> str:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        made = self.api("POST", f"3.0/mlflow/traces/{trace_id}/assessments", {"assessment": {
            "assessment_name": name, "trace_id": trace_id, "feedback": {"value": value},
            "source": {"source_type": source, "source_id": who},
            "create_time": now, "last_update_time": now, **more}})
        return str(made["assessment"]["assessment_id"])

    # -- expected values -----------------------------------------------------------

    def spans(self, capsule: str) -> list[dict[str, Any]]:
        """The spans NovaFabric says it sends for this capsule."""
        request = self.nova("request", self.capsules[capsule])
        spans = request["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert isinstance(spans, list)
        return spans

    def trace_id(self, capsule: str) -> str:
        return "tr-" + str(self.spans(capsule)[0]["traceId"])

    def scores(self, capsule: str) -> list[dict[str, Any]]:
        """The scores of a sealed capsule, which are kept outside it."""
        folder = self.work / "nova-home" / "scores" / self.capsules[capsule].name
        return [line for path in folder.glob("*.jsonl") for line in _lines(path)]


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def _run(argv: list[str], env: dict[str, str] | None = None, timeout: float = 600,
         cwd: Path | None = None) -> str:
    done = subprocess.run(
        argv, env=env, cwd=cwd, capture_output=True, text=True, check=False, timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError(
            f"{' '.join(argv[:4])} ... exited {done.returncode}:\n"
            f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done.stdout


# Also used by demo_from_wheel.py, which needs no MLflow.


def new_environment(work: Path) -> None:
    _run([sys.executable, "-m", "venv", str(work / "venv")])


def build_wheel(work: Path) -> str:
    """Build NovaFabric's wheel from this checkout."""
    _run([str(work / "venv" / "bin" / "python"), "-m", "pip", "wheel", "--quiet", "--no-deps",
          "--wheel-dir", str(work / "dist"), str(REPO)])
    (built,) = (work / "dist").glob("novafabric-*.whl")
    return str(built)


def install_wheel(work: Path, wheel: str, extras: str = "", *packages: str) -> None:
    _run([str(work / "venv" / "bin" / "python"), "-m", "pip", "install", "--quiet",
          f"{wheel}{extras}", *packages], timeout=1200)


def _digests(folder: Path) -> dict[str, str]:
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def _attributes(items: list[dict[str, Any]]) -> dict[str, Any]:
    """OTLP attributes as a dict; the two writers spell the value keys differently."""
    found: dict[str, Any] = {}
    for item in items:
        ((kind, value),) = item["value"].items()
        if kind in ("intValue", "int_value"):
            value = int(value)
        elif kind in ("arrayValue", "array_value"):
            value = [next(iter(entry.values())) for entry in value["values"]]
        found[item["key"]] = value
    return found


def _hex(encoded: str) -> str:
    return base64.b64decode(encoded).hex()


# -- checks: runs ------------------------------------------------------------------


@check("lookup", "lookup_run finds a run, and says not found only when the server does")
def _(live: Live) -> None:
    run_id = live.new_run()
    expect(live.nova("lookup", run_id, tracking_uri=live.relay.url)["status"], "found", "status")
    unknown = live.nova("lookup", "0" * 32, tracking_uri=live.relay.url)
    expect(unknown["status"], "not_found", "status of an unknown run")
    expect(live.nova("lookup", run_id)["status"], "not_checked", "status with no destination")


@check("link", "a link writes two tags on the run, only when asked, and only once")
def _(live: Live) -> None:
    run_id, capsule = live.new_run(), live.capsules["ok"]
    dry = live.nova("link", capsule, run_id, tracking_uri=live.relay.url)
    expect((dry["status"], live.nova_tags(run_id)), ("dry_run", {}), "a dry run")
    made = live.nova("link", capsule, run_id, tracking_uri=live.relay.url, dry_run=False)
    expect(made["status"], "published", "status")
    tags = {"novafabric.capsule.run_id": capsule.name,
            "novafabric.capsule.digest": made["capsule_digest"]}
    expect(live.nova_tags(run_id), tags, "the tags in MLflow")
    again = live.nova("link", capsule, run_id, tracking_uri=live.relay.url, dry_run=False)
    expect(again["status"], "already_linked", "the same link again")
    other = live.nova("link", live.capsules["full"], run_id,
                      tracking_uri=live.relay.url, dry_run=False)
    expect((other["status"], live.nova_tags(run_id)), ("conflict", tags), "another capsule")
    found = live.nova("check_link", made, capsule, live.relay.url)
    expect((found["capsule_matches"], found["tag_state"]), (True, "matches"), "check_link")
    live.api("POST", "2.0/mlflow/runs/set-tag", {
        "run_id": run_id, "key": "novafabric.capsule.digest", "value": "sha256:" + "0" * 64})
    found = live.nova("check_link", made, capsule, live.relay.url)
    expect((found["capsule_matches"], found["tag_state"]), (True, "differs"), "a changed tag")


@check("publish", "a capsule made with no server becomes one finished run, later")
def _(live: Live) -> None:
    capsule, to = live.capsules["offline"], {"experiment_id": live.experiment}
    expect(live.nova("publish", capsule, **to)["status"], "local_only", "with no destination")
    dry = live.nova("publish", capsule, tracking_uri=live.relay.url, **to)
    expect((dry["status"], live.runs_of("offline")), ("dry_run", []), "a dry run")
    made = live.nova("publish", capsule, tracking_uri=live.relay.url, dry_run=False, **to)
    expect(made["status"], "published", "status")
    (run,) = live.runs_of("offline")
    expect(run["info"]["run_id"], made["mlflow_run_id"], "the run in the experiment")
    expect(run["info"]["status"], "FINISHED", "its status")
    expect(run["info"]["run_name"], capsule.name, "its name")
    expect(live.nova_tags(made["mlflow_run_id"]), {
        "novafabric.capsule.run_id": capsule.name,
        "novafabric.sync.record_id": capsule.name,
        "novafabric.capsule.digest": made["capsule_digest"],
        "novafabric.slurm.job_id": SLURM["SLURM_JOB_ID"],
    }, "its tags")
    expect([k for k in ("metrics", "params") if run["data"].get(k)], [], "metrics, parameters")


@check("publish-again", "publishing again, or twice at once, makes no second run")
def _(live: Live) -> None:
    to = {"experiment_id": live.experiment, "tracking_uri": live.relay.url, "dry_run": False}
    again = live.nova("publish", live.capsules["offline"], **to)
    expect(again["status"], "already_published", "the same capsule again")
    expect(len(live.runs_of("offline")), 1, "runs of that capsule")
    rivals = [live.worker(), live.worker()]
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda nova: nova("publish", live.capsules["full"], **to), rivals))
    statuses = sorted(answer["status"] for answer in answers)
    if statuses not in (["already_published", "published"], ["publish_in_progress", "published"]):
        raise AssertionError(f"two publishers at once got {statuses}")
    expect(len(live.runs_of("full")), 1, "runs after two publishers at once")


@check("publish-lost-answer", "an answer that is lost after the run was made leaves one run")
def _(live: Live) -> None:
    to = {"experiment_id": live.experiment, "tracking_uri": live.relay.url, "dry_run": False}
    live.relay.lose = "/runs/create"
    first = live.nova("publish", live.capsules["lost"], **to)
    expect(live.relay.lose, None, "an answer was lost")
    expect(first["status"], "write_failed", "status without an answer")
    (run,) = live.runs_of("lost")
    expect(run["info"]["status"], "RUNNING", "the run that was made")
    second = live.nova("publish", live.capsules["lost"], **to)
    expect(second["status"], "already_published", "publishing again")
    (run,) = live.runs_of("lost")
    expect(run["info"]["status"], "FINISHED", "the same run, now closed")


@check("registry", "a model version is named by number, and drift in the registry is seen")
def _(live: Live) -> None:
    name, runs, to = "nova-live-credit", [live.new_run(), live.new_run()], {}
    to["registry_uri"] = live.relay.url

    def model(run_id: str) -> str:
        made = live.api("POST", "2.0/mlflow/model-versions/create", {
            "name": name, "source": f"runs:/{run_id}/model", "run_id": run_id})
        return str(made["model_version"]["version"])

    def champion(version: str) -> None:
        live.api("POST", "2.0/mlflow/registered-models/alias",
                 {"name": name, "alias": "champion", "version": version})

    def state(ref: dict[str, Any]) -> tuple[str, str, str | None]:
        now = live.nova("check_model", ref, live.relay.url)
        return now["version_state"], now["alias_state"], now["alias_version"]

    live.api("POST", "2.0/mlflow/registered-models/create", {"name": name})
    expect([model(run_id) for run_id in runs], ["1", "2"], "the versions made")
    champion("1")
    alias = live.nova("read_model", name, alias="champion", **to)
    number = live.nova("read_model", name, version="2", **to)
    expect((alias["version"], alias["source_run_id"], alias["alias"]), ("1", runs[0], "champion"),
           "the model behind an alias")
    expect((number["version"], number["source_run_id"], number["registry_source"]),
           ("2", runs[1], live.relay.url), "a model by number")
    for wrong in ({"version": "3"}, {"alias": "nobody"}, {"version": "champion"}):
        expect(live.nova.ask("read_model", name, **wrong, **to).get("raised"), "MlflowLinkError",
               f"asking for {wrong}")

    sealed = live.capsules["ok"]
    expect(live.nova.ask("record_model", sealed, number).get("raised"), "MlflowLinkError",
           "recording in a sealed capsule")
    plain = live.unsealed
    before = _digests(plain)
    # The capture ended before the alias was read, so the alias may have moved in between.
    expect(live.nova.ask("record_model", plain, alias).get("raised"), "MlflowLinkError",
           "recording an alias read after the run")
    expect(_digests(plain), before, "the files after a refusal")
    expect(live.nova("record_model", plain, number)["added"], True, "recording a version")
    expect(live.nova("record_model", plain, number)["added"], False, "recording it again")
    after = _digests(plain)
    expect([f for f in after if after[f] != before.get(f)], ["capsule.yaml"], "the changed files")
    if runs[1] not in (plain / "capsule.yaml").read_text(encoding="utf-8"):
        raise AssertionError("the capsule does not name the model's source run")

    said = live.nova("attest_model", sealed, name, "2", live.relay.url, live.work / "attest-keys")
    expect((said["model"], said["registry"]["sourceRunId"], said["sealStatus"]),
           ({"name": name, "version": "2"}, runs[1], "valid"), "the signed statement")
    # The whole list: MLflow gave the run but no logged model, and never gives the last two.
    expect(said["provenanceCompleteness"],
           {"grade": "source_linked",
            "missing": ["logged_model_id", "weights_digest", "execution_evidence"]},
           "the completeness grade of the signed statement")

    expect(state(alias), ("same", "same", "1"), "nothing changed")
    champion("2")
    expect(state(alias), ("same", "moved", "2"), "a moved alias")
    live.api("DELETE", "2.0/mlflow/model-versions/delete", {"name": name, "version": "1"})
    expect(state(alias), ("not_found", "moved", "2"), "a deleted version")
    live.api("DELETE", "2.0/mlflow/registered-models/delete", {"name": name})
    live.api("POST", "2.0/mlflow/registered-models/create", {"name": name})
    expect(model(runs[1]), "1", "the first version of the model made again")
    expect(state(alias), ("changed", "unreadable", None), "the same name and number, another model")
    again = live.nova("read_model", name, version="1", **to)
    live.api("DELETE", "2.0/mlflow/registered-models/delete", {"name": name})
    live.api("POST", "2.0/mlflow/registered-models/create", {"name": name})
    expect(model(runs[1]), "1", "the model made again from the same run")
    expect(state(again), ("changed", "not_used", None), "the same run, but made again")


@check("compare", "a run's calls are counted in every experiment, and a lost span gives no count")
def _(live: Live) -> None:
    capsule, run_id = live.capsules["ok"], live.new_run()
    other = live.api("POST", "2.0/mlflow/experiments/create", {"name": "nova-live-other"})
    done = subprocess.run(
        [live.python, str(HERE / "traces.py"), run_id, live.experiment, other["experiment_id"]],
        env={**live.env, "MLFLOW_TRACKING_URI": live.url}, cwd=live.work,
        capture_output=True, text=True, check=False, timeout=180)
    if done.returncode:
        raise RuntimeError(f"traces.py failed: {done.stderr[-2000:]}")

    def item(name: str) -> tuple[Any, ...]:
        said = live.nova("compare", capsule, run_id, tracking_uri=live.relay.url)
        expect(said["mlflow_run"], "found", "the run")
        found = {i["item"]: i for i in said["items"]}[name]
        return found["state"], found["reason"], found["capsule"], found["mlflow"]

    expect(item("outcome")[0], "same", "the outcome")
    said = live.nova("compare", capsule, run_id, tracking_uri=live.relay.url)
    theirs = {s["source"]: s for s in said["sources"]}["mlflow"]["denominator"]
    expect((theirs["basis"], theirs["executions"]), ("mlflow_trace_size_stats", None),
           "what MLflow states of the traces it stored")
    bounds = {i["item"]: i["lower_bound"] for i in said["items"]}
    expect(bounds["model_calls"][-1], "mlflow", "MLflow's count is a lower bound")
    expect(item("tool_calls"), ("same", None, 1, 1), "one tool call on both sides")
    # One model call was traced in the run's own experiment and one in another.
    expect(item("model_calls"), ("different", None, 1, 2), "the model calls")

    # A program that runs no capture hook: its empty counts give no verdict.
    root = live.work / "capsules" / "silent"
    done = subprocess.run(
        [live.nova_command, "capture", "--output-dir", str(root), "--", "true"],
        env=live.env, cwd=live.work, capture_output=True, text=True, check=False, timeout=180)
    if done.returncode:
        raise RuntimeError(f"nova capture of silent failed: {done.stderr[-2000:]}")
    (manifest,) = root.glob("*/capsule.yaml")
    said = live.nova("compare", manifest.parent, run_id, tracking_uri=live.relay.url)
    calls = {i["item"]: i for i in said["items"]}["model_calls"]
    expect((calls["state"], calls["reason"], calls["capsule"], calls["mlflow"]),
           ("inconclusive", "no_capture_hook", None, 2), "calls no hook could have seen")
    expect(calls["lower_bound"], ["capsule", "mlflow"], "both counts are lower bounds")
    ours = {s["source"]: s for s in said["sources"]}["capsule"]
    expect(ours["limits"], ["no_capture_hook"], "the limit the capsule names")

    with sqlite3.connect(live.work / "mlflow" / "mlflow.db", timeout=30) as store:
        store.execute("DELETE FROM spans WHERE experiment_id = ?", (other["experiment_id"],))
    expect(item("model_calls"), ("not_readable", "trace_spans_unavailable", 1, None),
           "the model calls after MLflow lost a span")


# -- checks: traces ----------------------------------------------------------------


@check("export", "a capsule becomes one trace with its nesting, names, tokens and status")
def _(live: Live) -> None:
    for capsule, state in (("ok", "OK"), ("full", "ERROR")):
        sent = live.nova("export", live.capsules[capsule], live.relay.url + "/v1/traces",
                         experiment_id=live.experiment, timeout_s=60)
        wanted = live.spans(capsule)
        expect((sent["status"], sent["spans_sent"]), ("accepted", len(wanted)), "the answer")
        trace = live.trace(live.trace_id(capsule))
        info = trace["trace_info"]
        expect(info["trace_location"]["mlflow_experiment"]["experiment_id"], live.experiment,
               "the experiment")
        expect(info["state"], state, f"the state of {capsule}")
        got = {_hex(span["span_id"]): span for span in trace["spans"]}
        expect(sorted(got), sorted(span["spanId"] for span in wanted), "span ids")
        for span in wanted:
            row = got[span["spanId"]]
            expect(row["name"], span["name"], "a span's name")
            expect(_hex(row.get("parent_span_id", "")), span.get("parentSpanId", ""),
                   f"the parent of {span['name']}")
            for ours, theirs in (("startTimeUnixNano", "start_time_unix_nano"),
                                 ("endTimeUnixNano", "end_time_unix_nano")):
                expect(int(row[theirs]), int(span[ours]), f"{ours} of {span['name']}")
            failed = span.get("status", {}).get("code") == 2
            expect(row.get("status", {}).get("code") == "STATUS_CODE_ERROR", failed,
                   f"an error on {span['name']}")
            stored = _attributes(row["attributes"])
            for key, value in _attributes(span["attributes"]).items():
                expect(stored.get(key), value, f"{key} of {span['name']}")
    names = {span["name"] for span in live.spans("full")}
    if not any("look_up" in name for name in names) or len(names) < 4:
        raise AssertionError(f"the capsule holds too little to test the export: {names}")


@check("export-tokens", "MLflow reads the token counts and the model of the exported calls")
def _(live: Live) -> None:
    info = live.trace(live.trace_id("ok"))["trace_info"]
    usage = json.loads(info.get("trace_metadata", {}).get("mlflow.trace.tokenUsage", "{}"))
    expect((usage.get("input_tokens"), usage.get("output_tokens")), TOKENS, "token usage")


@check("export-again", "the same trace sent again, also after a lost answer, is stored once")
def _(live: Live) -> None:
    before = live.trace(live.trace_id("ok"))["spans"]
    again = live.nova("export", live.capsules["ok"], live.relay.url + "/v1/traces",
                      experiment_id=live.experiment, timeout_s=60)
    expect(again["status"], "accepted", "the same trace again")
    expect(live.trace(live.trace_id("ok"))["spans"], before, "its spans")
    live.relay.lose = "/v1/traces"
    sent = live.nova("deliver", live.capsules["lost"], live.relay.url + "/v1/traces",
                     allowed_hosts=["127.0.0.1"], receipt_dir=live.work / "receipts",
                     headers={"x-mlflow-experiment-id": live.experiment}, timeout_s=60)
    expect((sent["status"], sent["attempts"]), ("accepted", 2), "delivery with a lost answer")
    receipt = json.loads(Path(sent["receipt_path"]).read_text(encoding="utf-8"))
    expect(receipt["possibly_duplicated"], True, "possibly_duplicated in the receipt")
    ids = live.traces()
    for capsule in ("ok", "lost"):
        expect(ids.count(live.trace_id(capsule)), 1, f"traces of {capsule}")
    expect(len(live.trace(live.trace_id("lost"))["spans"]), len(live.spans("lost")), "its spans")


@check("export-refused", "an experiment that does not exist gives a refusal, not a trace")
def _(live: Live) -> None:
    sent = live.nova("export", live.capsules["offline"], live.relay.url + "/v1/traces",
                     experiment_id="999999", timeout_s=60)
    expect((sent["status"], sent["http_status"]), ("rejected", 404), "the answer")
    expect(live.trace_id("offline") in live.traces(), False, "a trace was made")


# -- checks: feedback and scores -----------------------------------------------------


@check("feedback", "feedback becomes scores, once; an edit or a deletion there is a new record")
def _(live: Live) -> None:
    capsule, trace_id = live.capsules["ok"], live.trace_id("ok")
    who = REVIEW["reviewer"]
    good = live.assess(trace_id, "helpful", True, "HUMAN", who, rationale=REVIEW["why"],
                       metadata={"reviewer_role": "editor"})
    text = live.assess(trace_id, "tone", REVIEW["text"], "HUMAN", who)
    judge = live.assess(trace_id, "helpful", False, "LLM_JUDGE", "a-judge")

    def read(**more: object) -> dict[str, str]:
        items = live.nova("feedback", capsule, trace_id, tracking_uri=live.relay.url,
                          **more)["items"]
        return {item["assessment_id"]: item["status"] for item in items}

    expect(read(), {good: "imported", text: "imported", judge: "skipped_not_human"}, "import")
    lines = live.scores("ok")
    expect([(line["name"], line["source"]) for line in lines],
           [("helpful", "human"), ("tone", "human")], "the scores")
    expect(lines[0]["value"], True, "the value")
    kept = json.dumps(lines)
    expect([word for word in REVIEW.values() if word in kept], [], "review text in the capsule")
    expect(read(), {good: "already_imported", text: "already_imported",
                    judge: "skipped_not_human"}, "the same import again")
    expect(len(live.scores("ok")), 2, "scores after importing again")
    correction = live.assess(trace_id, "helpful", False, "HUMAN", who, overrides=good)
    expect(read()[correction], "imported", "a correction")
    last = live.scores("ok")[-1]
    expect((last["value"], last["supersedes"]), (False, lines[0]["score_id"]), "the correction")
    path = f"3.0/mlflow/traces/{trace_id}/assessments/{text}"
    live.api("PATCH", path, {"assessment": {
        "assessment_id": text, "trace_id": trace_id,
        "feedback": {"value": REVIEW["text"] + "-EDITED"}}, "update_mask": "feedback"})
    expect(read()[text], "revised", "a value edited in MLflow")
    expect(read()[text], "already_imported", "the edited value again")
    last = live.scores("ok")[-1]
    expect(last["supersedes"], lines[1]["score_id"], "what the edited value replaces")
    expect(REVIEW["text"] in json.dumps(last), False, "the edited text is in the capsule")
    live.api("DELETE", path)
    expect(read()[text], "withdrawn", "a deleted feedback")
    expect(read(sources=["human", "judge"])[judge], "imported", "a model judge, asked for")
    last = live.scores("ok")[-1]
    expect((last["source"], last["evaluator_id"]), ("judge", "mlflow:judge:a-judge"), "its score")


@check("scores", "scores of an MLflow evaluation are receipted, unverified, and drift is seen")
def _(live: Live) -> None:
    env = {**live.env, "MLFLOW_TRACKING_URI": live.url}
    made = json.loads(_run([live.python, str(HERE / "evaluate.py"), live.experiment],
                           env=env, timeout=180, cwd=live.work).splitlines()[-1])
    capsule = live.capsules["ok"]
    (right,), (wrong,) = made["right"], made["wrong"]
    for trace_id, name, value in ((right, "right", True), (wrong, "wrong", False)):
        receipt = live.nova("scores", capsule, trace_id, tracking_uri=live.relay.url)
        (score,) = receipt["scores"]
        expect((score["name"], score["value"], score["source_type"]),
               ("exact_match", value, "CODE"), f"the {name} answer")
        expect((score["grade"], score["scorer_version"], receipt["dataset_revision"]),
               ("imported_unverified", "unknown", "unknown"), "what MLflow does not record")
    expect(live.nova("check_scores", receipt, live.relay.url)["state"], "current", "unchanged")
    (feedback,) = [a for a in live.trace(wrong)["trace_info"]["assessments"]
                   if "feedback" in a]
    live.api("PATCH", f"3.0/mlflow/traces/{wrong}/assessments/{feedback['assessment_id']}",
             {"assessment": {"assessment_id": feedback["assessment_id"],
                             "trace_id": wrong, "feedback": {"value": True}},
              "update_mask": "feedback"})
    found = live.nova("check_scores", receipt, live.relay.url)
    expect((found["state"], found["changed"]), ("stale", [score["assessment_id"]]), "a new value")


@check("alarm", "scores of an MLflow evaluation feed the alarm; a run without one, or a shared "
                "trace, stops a pass")
def _(live: Live) -> None:
    env = {**live.env, "MLFLOW_TRACKING_URI": live.url}
    names, baseline = list(live.capsules), [1] * 20
    made = json.loads(_run([live.python, str(HERE / "evaluate.py"), live.experiment,
                            str(len(names))], env=env, timeout=180, cwd=live.work).splitlines()[-1])
    for traces in made.values():
        expect(len(set(traces)), len(names), "one trace per run")

    # One evaluated row stands for one run; ``shared`` puts the first row under every run.
    def alarm(answer: str, scored: list[str], listed: list[str], left_out: int,
              shared: bool = False) -> dict[str, Any]:
        receipts = [live.nova("scores", live.capsules[name],
                              made[answer][0 if shared else names.index(name)],
                              tracking_uri=live.relay.url, scorer_versions={"exact_match": "v1"})
                    for name in scored]
        return live.nova("alarm", [str(live.capsules[name]) for name in listed], receipts,
                         baseline, rule="the runs of this check",
                         candidates=len(listed) + left_out,
                         left_out={"left out by the check": left_out} if left_out else {})

    found = alarm("wrong", names, names, 0)
    expect((found["outcomes"], found["alarm"]["verdict"], found["alarm"]["fired"]),
           ([0] * len(names), "regression", True), "failed scores")
    expect(alarm("right", names, names, 0)["alarm"]["verdict"], "no-regression", "all passed")
    found = alarm("right", names, names, 0, shared=True)
    expect((found["reasons"], found["alarm"]["verdict"]),
           (["trace_reused"] * len(names), "inconclusive"), "one trace for every run")
    found = alarm("right", names[:-1], names, 0)
    expect((found["reasons"], found["alarm"]["verdict"]),
           ([None] * (len(names) - 1) + ["no_receipt"], "inconclusive"), "a run without a score")
    population = alarm("right", names, names[:-1], 1)["alarm"]["population"]
    expect((population["scored_not_listed"], population["selection"]["candidates"]),
           (1, len(names)), "a scored run that was left out")


@check("trigger", "saved scores trigger, or do not; an edited score is new evidence and a "
                  "deleted one leaves the run unknown")
def _(live: Live) -> None:
    env = {**live.env, "MLFLOW_TRACKING_URI": live.url}
    names = list(live.capsules)
    made = json.loads(_run([live.python, str(HERE / "evaluate.py"), live.experiment,
                            str(len(names))], env=env, timeout=180, cwd=live.work).splitlines()[-1])
    capsules = [str(live.capsules[name]) for name in names]

    def receipts(answer: str) -> list[dict[str, Any]]:
        return [live.nova("scores", capsule, trace, tracking_uri=live.relay.url,
                          scorer_versions={"exact_match": "v1"})
                for capsule, trace in zip(capsules, made[answer], strict=True)]

    def trigger(saved: list[dict[str, Any]], previous: object = None) -> dict[str, Any]:
        return live.nova("trigger", capsules, saved, capsules[0], previous=previous)

    right = trigger(receipts("right"))
    expect((right["state"], right["reasons"], right["coverage"]["evaluated"]),
           ("quiet", [], len(names)), "all passed")
    first = trigger(receipts("wrong"))
    expect((first["state"], bool(first["plan"])), ("triggered", True), "failed scores")
    expect(trigger(receipts("wrong"), first)["reasons"], ["no_new_evidence"], "nothing new")

    trace = made["wrong"][0]
    (feedback,) = [a for a in live.trace(trace)["trace_info"]["assessments"] if "feedback" in a]
    path = f"3.0/mlflow/traces/{trace}/assessments/{feedback['assessment_id']}"
    live.api("PATCH", path,
             {"assessment": {"assessment_id": feedback["assessment_id"],
                             "trace_id": trace, "feedback": {"value": True}},
              "update_mask": "feedback"})
    edited = trigger(receipts("wrong"), first)
    expect(("no_new_evidence" in edited["reasons"], edited["coverage"]["passed"]),
           (False, 1), "an edited score")
    live.api("DELETE", path)
    gone = trigger(receipts("wrong"))
    expect(gone["coverage"]["unknown_by_reason"], {"no_score": 1}, "a deleted score")


@check("prompt", "the prompt version a run loaded is recorded from MLflow's own object: a moved "
                 "alias gives the new version, and no template is stored")
def _(live: Live) -> None:
    root = live.work / "prompted"
    env = {**live.env, "MLFLOW_TRACKING_URI": live.url}
    _run([live.nova_command, "capture", "--output-dir", str(root), "--",
          live.python, str(HERE / "prompt_app.py")], env=env, timeout=180, cwd=live.work)
    (manifest,) = root.glob("*/capsule.yaml")
    lines = _lines(manifest.parent / "assets.jsonl")
    bound = [(line["asset_ref"], line["resolution"]["resolved_via"]) for line in lines[:3]]
    expect(bound, [("live-triage@1", "label"), ("live-triage@2", "label"),
                   ("live-chat@1", "explicit-version")], "the versions the run loaded")
    first = "sha256:" + hashlib.sha256(b"TEMPLATE-ONE {{ text }}").hexdigest()
    expect(lines[0]["resolution"]["resolved_content_hash"], first, "the first template's digest")
    expect([line["resolved_version"] for line in lines[3:]], ["unknown"], "a wrong reference")
    edges = _lines(manifest.parent / "lineage.jsonl")
    consumed = {e["target"].get("asset_ref") for e in edges if e["edge_type"] == "consumed"}
    expect({ref for ref, _via in bound} <= consumed, True, "the lineage edges")
    kept = [p.name for p in manifest.parent.rglob("*")
            if p.is_file() and b"TEMPLATE-" in p.read_bytes()]
    expect(kept, [], "files that hold a template")


# -- checks: traces from MLflow --------------------------------------------------------


def _start_nova_serve(live: Live) -> tuple[Relay, str]:
    port = _free_port()
    service = Service(
        [live.nova_command, "serve", "--experimental", "--no-browser", "--port", str(port),
         "--capsule-dir", str(live.work / "imported")],
        live.env, live.work / "nova-serve.log", f"http://127.0.0.1:{port}/api/health")
    live.services.append(service)
    service.start()
    token = (live.work / "nova-home" / ".serve-token").read_text(encoding="utf-8").strip()
    live.secrets.append(token)
    return Relay(port), token


@check("import", "MLflow's OTLP exporter makes one capsule of the calls, without their content, "
       "that names the trace")
def _(live: Live) -> None:
    relay, token = _start_nova_serve(live)
    folder = live.work / "imported"

    def trace(semconv: bool, credential: str) -> None:
        env = {**live.env, "MLFLOW_TRACKING_URI": live.url,
               "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": relay.url + "/api/otlp/v1/traces",
               "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
               "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"Authorization=Bearer%20{credential}",
               "OTEL_BSP_SCHEDULE_DELAY": "60000",  # one batch
               "MLFLOW_TRACE_ENABLE_OTLP_DUAL_EXPORT": "true"}
        if semconv:
            env["MLFLOW_ENABLE_OTEL_GENAI_SEMCONV"] = "true"
        _run([live.python, "-I", str(TRACER), "--trace"], env=env, timeout=120,
             cwd=live.work)

    def capsules() -> list[Path]:
        return sorted(manifest.parent for manifest in folder.rglob("capsule.yaml"))

    trace(True, "not-the-token")
    expect((len(relay.seen), capsules()), (1, []), "an export with a wrong token")
    trace(False, token)
    expect((len(relay.seen), capsules()), (2, []), "an export without GenAI attributes")
    trace(True, token)
    expect(len(relay.seen), 3, "requests")
    (capsule,) = capsules()
    (call,) = _lines(capsule / "model-calls.jsonl")
    expect((call["gen_ai.request.model"], call["gen_ai.usage.input_tokens"],
            call["gen_ai.usage.output_tokens"]), ("synthetic-model", 12, 7), "the model call")
    (tool,) = _lines(capsule / "tool-calls.jsonl")
    expect(tool["tool_name"], "synthetic_tool", "the tool call")
    held = b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())
    expect(b"CANARY" in held, False, "message content in the imported capsule")
    if b"CANARY" not in relay.seen[-1][2]:
        raise AssertionError("MLflow sent no content, so this shows nothing")

    path, headers, body = relay.seen[-1]
    again = urllib.request.Request(relay.url + path.split(" ")[1], body, {
        "Authorization": headers["authorization"], "Content-Type": headers["content-type"]})
    with _OPENER.open(again, timeout=60) as answer:
        expect(json.loads(answer.read())["capsule_id"], capsule.name, "the same export again")
    expect(capsules(), [capsule], "capsules after the same export again")
    # The capsule names the trace that MLflow kept, and no other of this program's traces.
    kept = [line["extensions"]["io.novafabric.mlflow"] for line in (call, tool)]
    expect(kept, [{"trace_id": kept[0]["trace_id"]}] * 2, "the MLflow trace of the calls")
    if bytes.fromhex(kept[0]["trace_id"].removeprefix("tr-")) not in body:
        raise AssertionError("the capsule names a trace that is not in the export")
    names = {span["name"] for span in live.trace(kept[0]["trace_id"])["spans"]}
    expect({"synthetic-chat", "synthetic_tool"} <= names, True, "the spans of that trace")
    live.imported = capsule


# -- checks: issues ----------------------------------------------------------------


def _issues(live: Live, *arguments: str, **env: str) -> Any:
    """The answer of ``issues.py``, which works as a user of MLflow would."""
    said = _run([live.python, str(HERE / "issues.py"), *arguments],
                env={**live.env, "MLFLOW_TRACKING_URI": live.url, **env}, timeout=180,
                cwd=live.work)
    return json.loads(said.splitlines()[-1])


class Refund:
    """One captured run of a refund agent with a bug, and its replays."""

    def __init__(self, live: Live, name: str, source: str, fixed: str, schema: str) -> None:
        self.live, self.name = live, name
        self.source, self.fixed, self.schema = (TO_FIX / f for f in (source, fixed, schema))
        self.folder = live.work / "refund" / name
        self.folder.mkdir(parents=True)
        # Only the forensic level keeps what a tool answered, which a replay needs.
        self.env = {**live.env, "NOVA_CAPTURE_LEVEL": "forensic", "NOVAFABRIC_SUGGEST": "0",
                    "HTTP_PROXY": live.nova_door, "HTTPS_PROXY": live.nova_door}
        program = str(self.folder / "agent.py")
        self.capsule = self._made(self.source, "recorded", "capture", "--output-dir",
                                  str(self.folder / "recorded"), "--", live.python, program)
        live.capsules[name] = self.capsule
        live.sealed[name] = _digests(self.capsule)

    def _made(self, source: Path, into: str, *command: str) -> Path:
        # A replay starts the recorded path again: what lies there is the code it runs.
        shutil.copy(source, self.folder / "agent.py")
        _run([self.live.nova_command, *command], env=self.env, cwd=self.live.work, timeout=180)
        (manifest,) = (self.folder / into).glob("*/capsule.yaml")
        return manifest.parent

    def replay(self, capsule: Path, source: Path, into: str) -> Path:
        return self._made(source, into, "replay", str(capsule), "--mode", "mocked",
                          "--output-dir", str(self.folder / into))

    def verdict(self, capsule: Path) -> dict[str, Any]:
        """The old and the fixed code replayed from *capsule*, judged by the example."""
        before = self.replay(capsule, self.source, "before")
        after = self.replay(capsule, self.fixed, "after")
        done = subprocess.run(
            [self.live.python, str(TO_FIX / "check.py"), str(capsule), str(before), str(after),
             "--before-source", str(self.source), "--after-source", str(self.fixed),
             "--schema", str(self.schema)],
            env=self.env, cwd=self.live.work, capture_output=True, text=True, check=False,
            timeout=300)
        if done.returncode not in (0, 1):
            raise RuntimeError(f"check.py exited {done.returncode}: {done.stderr[-2000:]}")
        checks = json.loads(done.stdout)["checks"]
        assert isinstance(checks, dict)
        return checks


def _follow(live: Live, trace_id: str, links: dict[str, dict[str, Any]]) -> str | Path:
    """Where a trace leads: its capsule, or why there is none. Read from the trace alone."""
    info = live.trace(trace_id)["trace_info"]
    run_id = info.get("trace_metadata", {}).get("mlflow.sourceRun")
    if run_id is None:
        return "no run"
    named = live.nova_tags(run_id).get("novafabric.capsule.run_id")
    # Compared with capsules that exist: a tag is never used as a path.
    found = [capsule for capsule in live.capsules.values() if capsule.name == named]
    if not found:
        return "no capsule"
    link = live.nova("check_link", links[run_id], found[0], live.relay.url)
    if link != {"capsule_matches": True, "tag_state": "matches"}:
        return "link conflict"
    return found[0]


@check("issue", "an issue made by hand leads to the capsules; two bugs are replayed and fixed, "
       "an import is refused")
def _(live: Live) -> None:
    if live.imported is None:
        raise AssertionError('"import" failed, so there is no imported capsule to try')
    imported = live.imported
    doors, models, requests = len(ClosedDoor.asked), len(ModelStandIn.asked), len(live.relay.seen)
    cases = [
        Refund(live, "refund-wrong", "agent.py", "agent_fixed.py", "no-second-refund.schema.json"),
        Refund(live, "refund-error", "agent_error.py", "agent_error_fixed.py",
               "no-refund-without-order.schema.json")]
    (call,) = _lines(cases[1].capsule / "tool-calls.jsonl")
    expect((call["status"], call["error"]["type"]), ("error", "ValueError"), "the failed tool")

    # Two linked runs, a run nobody captured and a trace in no run.
    runs = [live.new_run() for _ in range(3)]
    links = {run_id: live.nova("link", case.capsule, run_id, tracking_uri=live.relay.url,
                               dry_run=False) for case, run_id in zip(cases, runs, strict=False)}
    wrong, error, stray, loose = _issues(live, "trace", live.experiment, *runs, "-")
    # MLflow's own exporter sent this one; the import is all that NovaFabric knows of it.
    other = live.api("GET", "2.0/mlflow/experiments/get-by-name?experiment_name="
                     "synthetic-experiment")["experiment"]["experiment_id"]
    exported = _lines(imported / "tool-calls.jsonl")[0]["extensions"]["io.novafabric.mlflow"][
        "trace_id"]
    expect(live.traces(other).count(exported), 1, "the imported trace in MLflow")

    # An issue belongs to one experiment.
    wanted = [(live.experiment, "Refunds an order twice", sorted([wrong, stray, loose])),
              (live.experiment, "Refunds an order it did not find", [error]),
              (other, "Calls the wrong tool", [exported])]
    made = _issues(live, "open", json.dumps(wanted))
    issues = [(experiment, issue) for (experiment, _, _), issue in zip(wanted, made, strict=True)]
    marked = [traces for _, _, traces in wanted]
    expect([sorted(live.traces(experiment, f"issue.id = '{issue}'"))
            for experiment, issue in issues], marked, "the issues' traces, over REST")
    expect(_issues(live, "find", json.dumps(issues)), marked, "the same, with MLflow's client")
    expect(live.traces(only="issue.id = 'iss-none'"), [], "the traces of an unknown issue")

    def read() -> list[Any]:
        return [live.api("GET", f"3.0/mlflow/issues/{issue}")["issue"] for _, issue in issues]

    before = read()
    expect([issue["issue_id"] for issue in before], made, "the issues in MLflow")
    led = {trace_id: _follow(live, trace_id, links) for traces in marked for trace_id in traces}
    expect(led, {wrong: cases[0].capsule, error: cases[1].capsule, stray: "no capsule",
                 loose: "no run", exported: "no run"}, "where the traces lead")
    for case, trace_id in zip(cases, (wrong, error), strict=True):
        capsule = led[trace_id]
        assert isinstance(capsule, Path)
        checks = case.verdict(capsule)
        expect((len(checks), [name for name, held in checks.items() if not held]), (8, []),
               f"the checks of {case.name} that do not hold")

    # The draft handoff of the first fix takes its references from what the server holds.
    case, run_id, issue = cases[0], runs[0], made[0]
    live.assess(wrong, "refund_is_correct", False, "HUMAN", "a-reviewer")
    scored = live.nova("scores", case.capsule, wrong, tracking_uri=live.relay.url)
    (case.folder / "link-receipt.json").write_text(json.dumps(links[run_id]), encoding="utf-8")
    (case.folder / "score-receipt.json").write_text(json.dumps(scored), encoding="utf-8")
    replays = {name: str(next((case.folder / name).glob("*/capsule.yaml")).parent)
               for name in ("before", "after")}
    (case.folder / "capsules.json").write_text(
        json.dumps({"recorded": str(case.capsule), **replays}), encoding="utf-8")
    handoff = [live.python, str(TO_FIX / "handoff.py"), str(case.folder)]
    _run([*handoff, "--issue", issue], env=case.env, cwd=live.work, timeout=300)
    said = json.loads((case.folder / "handoff.json").read_text(encoding="utf-8"))
    expect(said["status"], "ready_for_human_review", "the handoff")
    expect(said["mlflow"], {"issue_id": issue, "trace_id": wrong, "run_id": run_id},
           "what the handoff names in MLflow")
    expect([(v["name"], v["value"], v["grade"]) for v in said["verdict"]],
           [("refund_is_correct", False, "imported_unverified")], "the verdict it carries")
    expect(said["capsules"]["recorded"]["linked_digest"],
           live.nova_tags(run_id)["novafabric.capsule.digest"], "the digest tagged on the run")
    _run([*handoff, "--verify"], env=case.env, cwd=live.work, timeout=300)

    refused = subprocess.run(
        [live.nova_command, "replay", str(imported), "--mode", "mocked", "--output-dir",
         str(live.work / "refund" / "imported")],
        env=cases[0].env, cwd=live.work, capture_output=True, text=True, check=False, timeout=180)
    expect((refused.returncode, "CapsuleNotReplayable" in refused.stdout + refused.stderr),
           (1, True), "a replay of the imported capsule")

    expect(read(), before, "the issues after all this")
    sent = [request for request, _, _ in live.relay.seen[requests:]]
    expect([r for r in sent if "/issues" in r], [], "NovaFabric's requests about issues")
    expect(ModelStandIn.asked[models:], [], "calls of the stand-in model")
    # MLflow's server asks GitHub for a price list. A detector would ask a model provider.
    hosts = {urllib.parse.urlsplit(asked.split()[1]).hostname or asked.split()[1].split(":")[0]
             for asked in ClosedDoor.asked[doors:]}
    expect([h for h in hosts if not h.endswith(("github.com", "githubusercontent.com"))], [],
           "other hosts that MLflow asked for")

    # No answer is not the answer "no traces".
    live.mlflow.stop()
    try:
        try:
            found = _issues(live, "find", json.dumps(issues), MLFLOW_HTTP_REQUEST_MAX_RETRIES="0")
        except RuntimeError as exc:
            expect(f"API request to {live.url}" in str(exc), True, f"MLflow's own error in {exc}")
        else:
            raise AssertionError(f"with the server down the search answered {found}")
    finally:
        live.mlflow.start()


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# -- checks: refusals, outage and egress -------------------------------------------------


@check("login", "a refused login or a missing permission is named, and writes nothing")
def _(live: Live) -> None:
    port, folder = _free_port(), live.work / "mlflow-login"
    folder.mkdir()
    url = f"http://127.0.0.1:{port}"
    admin, reader = (("admin", secrets.token_hex(12)), ("reader", secrets.token_hex(12)))
    live.secrets += [admin[1], reader[1]]
    config = folder / "auth.ini"
    config.write_text(
        "[mlflow]\ndefault_permission = NO_PERMISSIONS\n"
        f"database_uri = sqlite:///{folder / 'users.db'}\nadmin_username = {admin[0]}\n"
        "authorization_function = mlflow.server.auth:authenticate_request_basic_auth\n"
        "grant_default_workspace_access = false\n", encoding="utf-8")
    service = Service(
        [live.mlflow_command, "server", "--app-name", "basic-auth", "--backend-store-uri",
         f"sqlite:///{folder / 'mlflow.db'}", "--artifacts-destination",
         str(folder / "artifacts"), "--host", "127.0.0.1", "--port", str(port), "--workers", "1"],
        {**live.env, "MLFLOW_AUTH_CONFIG_PATH": str(config),
         "MLFLOW_AUTH_ADMIN_PASSWORD": admin[1],
         "MLFLOW_FLASK_SERVER_SECRET_KEY": secrets.token_hex(16)},
        folder / "server.log", f"{url}/health")
    live.services.append(service)
    service.start()

    def ask(path: str, body: object) -> Any:
        return live.api("POST", path, body, url=url, login=admin)

    ask("2.0/mlflow/users/create", {"username": reader[0], "password": reader[1]})
    experiment = ask("2.0/mlflow/experiments/create", {"name": "closed"})["experiment_id"]
    run_id = ask("2.0/mlflow/runs/create",
                 {"experiment_id": experiment, "start_time": 1})["run"]["info"]["run_id"]
    stranger = (reader[0], secrets.token_hex(12))
    live.secrets.append(stranger[1])
    capsule = live.capsules["ok"]
    for login, looked, refused in ((stranger, "unauthorized", 401), (reader, "forbidden", 403)):
        nova = live.worker(MLFLOW_TRACKING_USERNAME=login[0], MLFLOW_TRACKING_PASSWORD=login[1])
        expect(nova("lookup", run_id, tracking_uri=url)["status"], looked, "lookup_run")
        linked = nova("link", capsule, run_id, tracking_uri=url, dry_run=False)
        expect(linked["status"], "run_unavailable", f"link_run, {looked}")
        published = nova("publish", capsule, experiment_id=experiment, tracking_uri=url,
                         dry_run=False)["status"]
        if published not in ("run_unavailable", "write_failed"):
            raise AssertionError(f"publish_run, {looked}: {published}")
        sent = nova("export", capsule, url + "/v1/traces", experiment_id=experiment,
                    headers={"Authorization": _basic(*login)}, timeout_s=60)
        expect((sent["status"], sent["http_status"]), ("rejected", refused), "export_to_mlflow")
        expect(nova.ask("feedback", capsule, live.trace_id("ok"), tracking_uri=url)["raised"],
               "MlflowLinkError", "import_feedback")
    runs = ask("2.0/mlflow/runs/search", {"experiment_ids": [experiment]}).get("runs", [])
    expect([run["info"]["run_id"] for run in runs], [run_id], "runs of the closed experiment")
    expect([t["key"] for t in runs[0]["data"].get("tags", []) if "nova" in t["key"]], [], "tags")
    # MLflow also takes the login in the address, and prints that address when a run ends.
    address = url.replace("//", f"//{admin[0]}:{admin[1]}@")
    sent = live.nova("publish", capsule, experiment_id=experiment, tracking_uri=address,
                     dry_run=False)
    expect(sent["status"], "published", "publish_run with the right login")
    expect(admin[1] in json.dumps(sent), False, "the password is in the receipt")
    service.stop()


@check("outage", "with the server down each call says so; when it is back the work is done once")
def _(live: Live) -> None:
    nova = live.worker(MLFLOW_HTTP_REQUEST_MAX_RETRIES="0")  # the default waits minutes
    capsule, run_id = live.capsules["late"], live.new_run()
    trace_id = live.trace_id("ok")
    to = {"experiment_id": live.experiment, "dry_run": False}
    before = live.scores("ok")
    live.mlflow.stop()
    # Not through the relay: the point is an address where nothing listens.
    expect(nova("lookup", run_id, tracking_uri=live.url)["status"], "unreachable", "lookup_run")
    for action, arguments, keywords in (
        ("link", (capsule, run_id), {"dry_run": False}), ("publish", (capsule,), to)):
        status = nova(action, *arguments, tracking_uri=live.url, **keywords)["status"]
        expect(status, "run_unavailable", action)
    sent = nova("deliver", capsule, live.url + "/v1/traces", allowed_hosts=["127.0.0.1"],
                receipt_dir=live.work / "receipts", max_attempts=2,
                headers={"x-mlflow-experiment-id": live.experiment})
    expect((sent["status"], sent["possibly_delivered"]), ("unreachable", False), "delivery")
    expect(nova.ask("feedback", live.capsules["ok"], trace_id, tracking_uri=live.url)["raised"],
           "MlflowLinkError", "import_feedback")
    expect(live.scores("ok"), before, "the scores")
    live.mlflow.start()
    expect(live.runs_of("late"), [], "runs made while the server was down")
    published = nova("publish", capsule, tracking_uri=live.url, **to)
    expect((published["status"], len(live.runs_of("late"))), ("published", 1), "publish_run")
    linked = nova("link", live.capsules["ok"], run_id, tracking_uri=live.url, dry_run=False)
    expect(linked["status"], "published", "link_run")
    sent = nova("export", capsule, live.url + "/v1/traces", experiment_id=live.experiment,
                timeout_s=60)
    expect((sent["status"], live.traces().count(live.trace_id("late"))), ("accepted", 1), "trace")


@check("card", "a proof card kept in MLflow gives a command that works with the server gone")
def _(live: Live) -> None:
    run_id, name = live.new_run(), "novafabric-proof-card.md"
    # This capsule holds a tool result, so the check on content below covers the card too.
    made = live.nova("log_card", live.capsules["full"], run_id, name, live.relay.url)
    expect(made["verdict"], "verified", "the card")
    where = live.run(run_id)["info"]["artifact_uri"].removeprefix("mlflow-artifacts:/").lstrip("/")
    with _OPENER.open(f"{live.url}/api/2.0/mlflow-artifacts/artifacts/{where}/{name}",
                      timeout=60) as answer:
        stored = answer.read().decode("utf-8")
    expect(stored, made["text"], "the card in MLflow")
    (command,) = [line.strip() for line in stored.splitlines() if line.startswith("    ")]
    expect(command, "nova verify <capsule-directory>", "the command on the card")

    # A reader elsewhere: the capsule and the command, but no key, seal log or server.
    received = live.work / "received" / "capsule"
    shutil.copytree(live.capsules["full"], received)
    env = {**live.env, "HOME": str(live.work / "received"),
           "NOVAFABRIC_HOME": str(live.work / "received" / "nova-home"),
           "HTTP_PROXY": live.nova_door, "HTTPS_PROXY": live.nova_door}
    argv = [live.nova_command, *shlex.split(
        command.removeprefix("nova ").replace("<capsule-directory>", shlex.quote(str(received))))]
    live.mlflow.stop()
    try:
        _run(argv, env=env)
        with (received / "tool-calls.jsonl").open("a", encoding="utf-8") as calls:
            calls.write("{}\n")
        edited = subprocess.run(argv, env=env, capture_output=True, check=False, timeout=120)
        expect(edited.returncode, 1, "the exit code for an edited copy")
    finally:
        live.mlflow.start()


@check("content", "no prompt, completion, tool data, token, path or host name reached MLflow")
def _(live: Live) -> None:
    # What the checks themselves put into MLflow is not on this list.
    words = ["MUST-STAY-LOCAL", FAKE_TOKEN, str(live.work), socket.gethostname()]
    held = b"".join(p.read_bytes() for p in live.capsules["full"].rglob("*") if p.is_file())
    if b"RESULT-MUST-STAY-LOCAL" not in held:
        raise AssertionError("the capsule holds no tool result, so this shows nothing")
    if len(live.relay.seen) < 30:
        raise AssertionError(f"only {len(live.relay.seen)} requests were seen")
    for request, headers, body in live.relay.seen:
        sent = f"{request} {json.dumps(headers)} {body.decode(errors='replace')}"
        expect([word for word in words if word in sent], [], f"in {request.split('?')[0]}")
    for path in (live.work / "mlflow").rglob("*"):
        if path.is_file():
            stored = path.read_bytes()
            expect([w for w in words[:2] if w.encode() in stored], [], f"in {path.name}")


@check("egress", "NovaFabric's processes asked for no other host; no credential was printed")
def _(live: Live) -> None:
    expect(NovaDoor.asked, [], "requests to other hosts")
    if len(live.secrets) < 4:
        raise AssertionError("an earlier check stopped early, so not every login was used")
    said = (live.work / "nova-side.log").read_text(encoding="utf-8", errors="replace")
    expect([secret for secret in live.secrets if secret in said], [], "credentials in the log")


@check("capsules", "every capsule is byte for byte what it was, and its seal verifies offline")
def _(live: Live) -> None:
    live.mlflow.stop()
    for name, capsule in live.capsules.items():
        expect(_digests(capsule), live.sealed[name], f"the files of {name}")
        _run([live.nova_command, "verify", str(capsule)], env=live.env)


def prepare(live: Live) -> None:
    for name in ("home", "nova-home", "receipts", "capsules", "imported", "mlflow"):
        (live.work / name).mkdir()
    model_url = _serve(ModelStandIn)
    # Made before there is a key to seal with, and changed by a check, so kept apart.
    live.capture("unsealed", "ok", None, model_url)
    live.unsealed = live.capsules.pop("unsealed")
    del live.sealed["unsealed"]
    _run([live.nova_command, "seal", "init"], env=live.env)
    # No MLflow is running yet. "forensic" also keeps the tool's arguments and result.
    runs = [("ok", "ok", None), ("full", "fail", "forensic"), ("offline", "ok", None),
            ("lost", "ok", None), ("late", "ok", None)]
    with ThreadPoolExecutor(2) as pool:
        for done in [pool.submit(live.capture, *run, model_url) for run in runs]:
            done.result()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-mlflow-live",
                        help="new or empty folder for everything this writes")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    work.mkdir(parents=True, exist_ok=True)
    # So that a `kill` also stops the servers.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    live = Live(work)
    began = time.monotonic()
    failed = 0
    try:
        steps: list[tuple[str, Callable[[], None]]] = [
            ("install", lambda: live.install(args.nova_wheel)),
            ("capture", lambda: prepare(live)),
            ("start MLflow", live.start),
        ]
        for step, action in steps:
            print(f"... {step} ({time.monotonic() - began:.0f} s)", flush=True)
            try:
                action()
            except Exception:
                print(f"FAIL  set-up: {step}\n{traceback.format_exc()}"
                      f"FAIL: set-up failed, no check was run; everything is in {work}")
                return 1
        for name, text, function in CHECKS:
            try:
                function(live)
            except Exception as exc:
                failed += 1
                print(f"FAIL  {name}: {text}\n      {type(exc).__name__}: {exc}", flush=True)
            else:
                print(f"PASS  {name}: {text}", flush=True)
    finally:
        live.stop()
    print(f"{'FAIL' if failed else 'PASS'}: {len(CHECKS)} checks, {failed} failed, "
          f"{time.monotonic() - began:.0f} s; everything is in {work}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
