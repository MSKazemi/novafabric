#!/usr/bin/env python3
"""Check the OTLP trace export against a real, self-hosted Langfuse v4.

Prints ``PASS`` or ``FAIL`` per check and exits 1 on any ``FAIL``. Run it on a
throwaway machine with Docker: it starts Langfuse's own compose file, pinned by
commit and digest, with made-up credentials, on loopback only. It captures
synthetic runs, exports them and reads them back through Langfuse's public API.
Three checks go the other way: they import what Langfuse's own SDK sends, traces read
through the observations API, and scores made in Langfuse. ``coexist`` captures an agent
that Langfuse's SDK traces, so that one run has a trace and a capsule. ``two-projects``
adds a second project and tries to mix the two. The last three export many runs at once,
one run of many calls, and delete a trace.

The containers and their volumes are removed at the end. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import gzip
import hashlib
import http.client
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]

LANGFUSE_VERSION = "4.104.0"
# The commit of tag v4.104.0: a tag can be moved.
COMPOSE_URL = (
    "https://raw.githubusercontent.com/langfuse/langfuse/"
    "55d27b274ff35580877c2d347d397d5f3c4f88bb/docker-compose.yml"
)
COMPOSE_SHA256 = "a1abd7f9985171529fc61e473bbf447dfb49f3cc1c49a8573fca0427d86357ee"
IMAGES = {
    "langfuse-web": f"docker.io/langfuse/langfuse:{LANGFUSE_VERSION}@sha256:"
                    "4f72a88205d13b84467f96565af8a587eac76f87831caa40bb56d5f5fea8a2ce",
    "langfuse-worker": f"docker.io/langfuse/langfuse-worker:{LANGFUSE_VERSION}@sha256:"
                       "58e98e4bc370dabc22985d20ffc69d40d02cbf80ee1368d0484ea5ef4b904ac0",
    "clickhouse": "docker.io/clickhouse/clickhouse-server:26.3.62.3@sha256:"
                  "de3e47c64078aa196dae2349e048fc98ba81947f651f5c20e06e46baea8ae40a",
    "minio": "cgr.dev/chainguard/minio@sha256:"
             "c993248207127cc1e7d551822093bfc1c23b11b23fa27dea9b97544de95571b7",
    "redis": "docker.io/redis:7@sha256:"
             "19f8c410eb398a34e767a57c9fd37cb9fb6e8c7b34439db8e8b856d861c10669",
    "postgres": "docker.io/postgres:17@sha256:"
                "00bac32e99d4924150fa2a55aa5ae7ef0cea493b04f9484af55219ca20152a57",
}
PROJECT = "nova-langfuse-live"
OPENAI_VERSION = "3.76.1"
SDK_VERSION = "5.3.0"
TRACES = "/api/public/otel/v1/traces"
# What the offline tests take for Langfuse's answers; the "answers" check compares them.
ANSWERS = REPO / "tests" / "fixtures" / "otlp" / f"langfuse-{LANGFUSE_VERSION}-answers.json"
MODEL = "nova-live-model-2026"  # what the stand-in model says it is
TOKENS = (120, 30)
PRICES = (0.001, 0.002)  # USD per input and output token, made up
MIN_MEMORY_GIB = 14  # a "16 GiB" machine reports a little less
START_TIMEOUT_S = 900
ARRIVAL_TIMEOUT_S = 180
DELETION_TIMEOUT_S = 900  # Langfuse deletes in a background job: usually within 15 minutes
PARALLEL_RUNS = 6
RESENDS = 3  # of the first of them, at the same time
FAN_OUT_CALLS = 1000

# Made up, and in two pieces so that no secret scanner reports this file.
FAKE_TOKEN = "sk-" + "ant-" + "A1b2C3d4" * 5
CONTENT = {
    "NOVA_LIVE_PROMPT": f"PROMPT-MUST-STAY-LOCAL {FAKE_TOKEN}",
    "NOVA_LIVE_ARGUMENT": f"ARGUMENT-MUST-STAY-LOCAL {FAKE_TOKEN}",
    "NOVA_LIVE_RESULT": f"RESULT-MUST-STAY-LOCAL {FAKE_TOKEN}",
}
COMPLETION = f"COMPLETION-MUST-STAY-LOCAL {FAKE_TOKEN}"
LEAKS = ("MUST-STAY-LOCAL", FAKE_TOKEN)
SCORE_COMMENT = "a made-up comment that must not be imported"
SCORE_TIME = "2026-12-01T10:00:00.000Z"

CHECKS: list[tuple[str, str, Callable[[Live], None]]] = []


def check(name: str, text: str) -> Callable[[Callable[[Live], None]], Callable[[Live], None]]:
    def add(function: Callable[[Live], None]) -> Callable[[Live], None]:
        CHECKS.append((name, text, function))
        return function

    return add


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        raise AssertionError(f"{what}: expected {wanted!r}, got {actual!r}")


class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def read_body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("content-length", "0")))

    def answer(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ModelStandIn(_Quiet):
    """An OpenAI-style chat endpoint; the model ``nova-live-broken`` answers 500."""

    delay = 0.2  # so that a latency of zero cannot pass for the real one

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        model = json.loads(self.read_body())["model"]
        time.sleep(self.delay)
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


class InstantStandIn(ModelStandIn):
    """For runs whose time is not looked at."""

    delay = 0


class LostAnswer(_Quiet):
    """Passes requests on to Langfuse, but the first one never gets its answer."""

    upstream_port = 0
    bodies: list[bytes] = []

    def do_POST(self) -> None:  # noqa: N802
        body = self.read_body()
        first = not self.bodies
        self.bodies.append(body)
        upstream = http.client.HTTPConnection("127.0.0.1", self.upstream_port, timeout=30)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
        upstream.request("POST", self.path, body, headers)
        reply = upstream.getresponse()
        answer = reply.read()
        if first:
            # Langfuse writes in batches of a second: keep the two copies apart.
            time.sleep(5)
            self.close_connection = True
            return
        self.answer(reply.status, answer)


class Recorder(_Quiet):
    """Passes the SDK's requests on to Langfuse and keeps the trace exports."""

    upstream_port = 0
    exports: list[bytes] = []

    def _pass_on(self) -> None:
        body = self.read_body()
        if self.command == "POST" and self.path == TRACES:
            zipped = self.headers.get("content-encoding") == "gzip"
            self.exports.append(gzip.decompress(body) if zipped else body)
        upstream = http.client.HTTPConnection("127.0.0.1", self.upstream_port, timeout=30)
        dropped = ("host", "connection", "accept-encoding")
        headers = {k: v for k, v in self.headers.items() if k.lower() not in dropped}
        upstream.request(self.command, self.path, body, headers)
        reply = upstream.getresponse()
        self.answer(reply.status, reply.read())

    do_GET = do_POST = _pass_on  # noqa: N815 -- http.server's names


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


class Live:
    """The running Langfuse, NovaFabric's environment, the capsules and the results."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.python = str(work / "nova-venv" / "bin" / "python")
        self.nova = str(work / "nova-venv" / "bin" / "nova")
        self.sdk_python = str(work / "sdk-venv" / "bin" / "python")
        # NovaFabric and Langfuse's SDK together, as in an agent that uses both.
        self.both_python = str(work / "both-venv" / "bin" / "python")
        self.both_nova = str(work / "both-venv" / "bin" / "nova")
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.secret_key = "sk-" + "lf-" + secrets.token_hex(16)
        self.public_key = "pk-" + "lf-" + secrets.token_hex(16)
        self.project_id = "nova-live-project"
        self.settings: dict[str, str] = {}
        self.capsules: dict[str, Path] = {}
        self.requests: dict[str, dict[str, Any]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.read: dict[str, list[dict[str, Any]]] = {}
        self.sdk_trace_id = ""  # of the trace with content, once "prompt-link" made it
        self.rows_while_down: int | None = None
        # Only what Docker needs: compose prefers the caller's variables to its env file.
        self.docker_env = {k: v for k, v in os.environ.items()
                           if k in ("PATH", "HOME", "XDG_RUNTIME_DIR") or k.startswith("DOCKER_")}
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(work / "home"),
            "NOVAFABRIC_HOME": str(work / "nova-home"),
        }

    # -- set-up ----------------------------------------------------------------

    def install(self, nova_wheel: str | None) -> None:
        _run([sys.executable, "-m", "venv", str(self.work / "nova-venv")])
        pip = [self.python, "-m", "pip", "install", "--quiet"]
        if nova_wheel is None:
            _run([self.python, "-m", "pip", "wheel", "--quiet", "--no-deps",
                  "--wheel-dir", str(self.work / "dist"), str(REPO)])
            (built,) = (self.work / "dist").glob("novafabric-*.whl")
            nova_wheel = str(built)
        # The extra reads the protobuf that Langfuse's SDK sends.
        _run([*pip, f"{nova_wheel}[otlp]", f"openai=={OPENAI_VERSION}"])
        # Apart, so that the SDK's requirements do not change NovaFabric's.
        _run([sys.executable, "-m", "venv", str(self.work / "sdk-venv")])
        _run([self.sdk_python, "-m", "pip", "install", "--quiet",
              f"langfuse=={SDK_VERSION}", f"openai=={OPENAI_VERSION}"])
        _run([sys.executable, "-m", "venv", str(self.work / "both-venv")])
        _run([self.both_python, "-m", "pip", "install", "--quiet",
              nova_wheel, f"langfuse=={SDK_VERSION}", f"openai=={OPENAI_VERSION}"])

    def configure(self) -> None:
        """Write the pinned compose file, the pins on top of it and the credentials."""
        with urllib.request.urlopen(COMPOSE_URL, timeout=60) as answer:
            official = answer.read()
        expect(hashlib.sha256(official).hexdigest(), COMPOSE_SHA256, "SHA-256 of the compose file")
        (self.work / "docker-compose.yml").write_bytes(official)
        (self.work / "pins.yml").write_text(self.pins(), encoding="utf-8")
        self.settings = self.credentials()
        self.write_settings()

    def write_settings(self) -> None:
        env_file = self.work / "langfuse.env"
        env_file.touch(mode=0o600)
        env_file.write_text(
            "".join(f"{k}={v}\n" for k, v in self.settings.items()), encoding="utf-8")

    def pins(self) -> str:
        lines = ["services:"]
        for service, image in IMAGES.items():
            # Upstream publishes Langfuse and MinIO on every interface.
            ports = (f'!override ["127.0.0.1:{self.port}:3000"]'
                     if service == "langfuse-web" else "!reset []")
            lines += [f"  {service}:", f"    image: {image}",
                      "    restart: on-failure", f"    ports: {ports}"]
        return "\n".join(lines) + "\n"

    def credentials(self) -> dict[str, str]:
        postgres, minio = secrets.token_hex(16), secrets.token_hex(16)
        return {
            "NEXTAUTH_URL": self.url,
            "NEXTAUTH_SECRET": secrets.token_hex(32),
            "SALT": secrets.token_hex(32),
            "ENCRYPTION_KEY": secrets.token_hex(32),
            "TELEMETRY_ENABLED": "false",
            "POSTGRES_PASSWORD": postgres,
            "DATABASE_URL": f"postgresql://postgres:{postgres}@postgres:5432/postgres",
            "CLICKHOUSE_PASSWORD": secrets.token_hex(16),
            "REDIS_AUTH": secrets.token_hex(16),
            "MINIO_ROOT_PASSWORD": minio,
            "LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY": minio,
            "LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY": minio,
            "LANGFUSE_S3_BATCH_EXPORT_SECRET_ACCESS_KEY": minio,
            "LANGFUSE_INIT_ORG_ID": "nova-live-org",
            "LANGFUSE_INIT_ORG_NAME": "nova-live",
            **self.project_settings(),
        }

    def project_settings(self) -> dict[str, str]:
        return {
            "LANGFUSE_INIT_PROJECT_ID": self.project_id,
            "LANGFUSE_INIT_PROJECT_NAME": self.project_id,
            "LANGFUSE_INIT_PROJECT_PUBLIC_KEY": self.public_key,
            "LANGFUSE_INIT_PROJECT_SECRET_KEY": self.secret_key,
        }

    @contextlib.contextmanager
    def signed_in_as(self, other: Live) -> Iterator[None]:
        """Use the keys and id of *other*'s project for the calls and exports in the block."""
        mine = self.secret_key, self.public_key, self.project_id
        self.secret_key, self.public_key, self.project_id = (
            other.secret_key, other.public_key, other.project_id)
        try:
            yield
        finally:
            self.secret_key, self.public_key, self.project_id = mine

    def second_project(self) -> Live:
        """Another project of the same Langfuse: it makes the one its settings name at start."""
        other = Live(self.work)
        other.project_id = "nova-live-other-project"
        self.settings |= other.project_settings()
        self.write_settings()
        self.compose("up", "--detach", "langfuse-web", timeout=START_TIMEOUT_S)
        with self.signed_in_as(other):
            self.wait_until_ready()
        return other

    def compose(self, *arguments: str, timeout: float = 300) -> str:
        return _run(["docker", "compose", "--project-name", PROJECT,
                     "--env-file", str(self.work / "langfuse.env"),
                     "-f", str(self.work / "docker-compose.yml"),
                     "-f", str(self.work / "pins.yml"), *arguments],
                    env=self.docker_env, timeout=timeout)

    def start(self) -> None:
        # Named, so that the AI gateway in the same file is not started.
        self.compose("up", "--detach", "langfuse-web", "langfuse-worker", timeout=START_TIMEOUT_S)
        self.wait_until_ready()

    def wait_until_ready(self) -> None:
        def ready() -> bool:
            try:
                return "data" in self.api("GET", "/api/public/v2/observations?limit=1")
            except (OSError, http.client.HTTPException, ValueError):
                return False

        _until(ready, START_TIMEOUT_S, "Langfuse's API")

    def stop(self) -> None:
        if not (self.work / "pins.yml").exists():
            return
        try:
            logs = self.compose("logs", "--no-color", "--timestamps")
            (self.work / "langfuse.log").write_text(logs, encoding="utf-8")
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"cannot keep the container logs: {exc}", flush=True)
        self.compose("down", "--volumes", "--remove-orphans")

    # -- Langfuse ----------------------------------------------------------------

    def api(self, method: str, path: str, body: object = None) -> Any:
        return json.loads(self.raw(method, path, body))

    def raw(
        self, method: str, path: str, body: object = None, key_pair: bool = False
    ) -> bytes:
        """The bytes of the answer. *key_pair*: sign in with both keys, as ``curl --user`` does."""
        request = urllib.request.Request(self.url + path, method=method)
        if key_pair:
            pair = base64.b64encode(f"{self.public_key}:{self.secret_key}".encode()).decode()
            request.add_header("Authorization", f"Basic {pair}")
        else:
            request.add_header("Authorization", f"Bearer {self.secret_key}")
            request.add_header("langfuse-project-id", self.project_id)
        request.add_header("Content-Type", "application/json")
        data = None if body is None else json.dumps(body).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, data, timeout=30) as answer:
            data = answer.read()
        assert isinstance(data, bytes)
        return data

    def observations(self, trace_id: str | None = None) -> list[dict[str, Any]]:
        """Every row the public API lists, for one trace or for the whole project."""
        query = {
            "limit": "100",
            "fields": "core,basic,time,io,metadata,model,usage,prompt,metrics,trace_context",
            "expandMetadata": "attributes,resourceAttributes,scope",
        }
        if trace_id:
            query["traceId"] = trace_id
        rows: list[dict[str, Any]] = []
        for _ in range(100):  # an empty page can have a next one
            page = self.api("GET", f"/api/public/v2/observations?{urllib.parse.urlencode(query)}")
            rows += page["data"]
            if not (cursor := page["meta"].get("cursor")):
                return rows
            query["cursor"] = cursor
        raise AssertionError("the API never stopped giving a next page")

    def clickhouse(self, query: str) -> str:
        shell = ('exec clickhouse-client --user "$CLICKHOUSE_USER"'
                 ' --password "$CLICKHOUSE_PASSWORD" --query "$0"')
        return self.compose("exec", "-T", "clickhouse", "sh", "-c", shell, query).strip()

    def stored_rows(self, name: str) -> int:
        """Rows in the table behind the API, copies that are not merged yet included."""
        trace_id = self.spans(name)[0]["traceId"]
        return int(self.clickhouse(
            f"SELECT count() FROM events_core WHERE trace_id = '{trace_id}'"))

    # -- capsules and exports ----------------------------------------------------

    def capture(
        self, name: str, mode: str, level: str | None, model_url: str,
        program: tuple[str, ...] | None = None,
    ) -> None:
        """Capture ``agent.py``, or *program*: a script of this folder and its arguments."""
        argv = [str(HERE / "agent.py"), mode] if program is None else [
            str(HERE / program[0]), *program[1:]]
        env = {**self.env, **CONTENT, "NOVA_LIVE_MODEL_URL": model_url}
        if level:
            env["NOVA_CAPTURE_LEVEL"] = level
        root = self.work / "capsules" / name
        done = subprocess.run(
            [self.nova, "capture", "--output-dir", str(root), "--",
             self.python, *argv],
            env=env, cwd=self.work, capture_output=True, text=True, check=False, timeout=120)
        wanted = 0 if mode == "ok" else 3
        if done.returncode != wanted:
            raise RuntimeError(f"nova capture of {name} exited {done.returncode}, not {wanted}:\n"
                               f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
        (manifest,) = root.glob("*/capsule.yaml")
        self.capsules[name] = manifest.parent
        self.requests[name] = self.sender("describe", str(manifest.parent))

    def capture_coexist(
        self, name: str, mode: str, langfuse_url: str, model_url: str
    ) -> tuple[Path, str]:
        """Run ``coexist.py`` under ``nova capture``; the capsule and Langfuse's trace id."""
        trace_file = self.work / f"trace-id-of-{name}"
        env = {**self.env, **CONTENT, "NOVA_LIVE_MODEL_URL": model_url,
               "NOVA_LIVE_TRACE_FILE": str(trace_file), "LANGFUSE_BASE_URL": langfuse_url,
               "LANGFUSE_PUBLIC_KEY": self.public_key, "LANGFUSE_SECRET_KEY": self.secret_key}
        root = self.work / "capsules" / name
        done = subprocess.run(
            [self.both_nova, "capture", "--output-dir", str(root), "--",
             self.both_python, str(HERE / "coexist.py"), mode],
            env=env, cwd=self.work, capture_output=True, text=True, check=False, timeout=180)
        wanted = 0 if mode == "ok" else 3
        if done.returncode != wanted:
            raise RuntimeError(f"nova capture of {name} exited {done.returncode}, not {wanted}:\n"
                               f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
        (manifest,) = root.glob("*/capsule.yaml")
        trace_id = trace_file.read_text(encoding="utf-8")
        expect(len(trace_id), 32, "length of Langfuse's trace id")
        return manifest.parent, trace_id

    def sender(
        self, *arguments: str, secret_key: str | None = None, basic: bool = False
    ) -> dict[str, Any]:
        env = {**self.env, "LANGFUSE_SECRET_KEY": secret_key or self.secret_key,
               "LANGFUSE_PROJECT_ID": self.project_id, "NOVA_LIVE_BASIC": "1" if basic else ""}
        answer = json.loads(_run([self.python, str(HERE / "send.py"), *arguments], env=env))
        assert isinstance(answer, dict)
        return answer

    def send(self, result: str, capsule: str, endpoint: str, secret_key: str | None = None,
             basic: bool = False) -> None:
        self.results[result] = self.sender(
            "send", endpoint + TRACES, str(self.work / "receipts"), str(self.capsules[capsule]),
            secret_key=secret_key, basic=basic)

    def spans(self, name: str) -> list[dict[str, Any]]:
        spans = self.requests[name]["request"]["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert isinstance(spans, list)
        return spans

    def receipt(self, result: str) -> dict[str, Any]:
        receipt = json.loads(Path(self.results[result]["receipt"]).read_text(encoding="utf-8"))
        assert isinstance(receipt, dict)
        return receipt

    def pairs(self, name: str) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        """Each exported span with the observation Langfuse made of it."""
        by_id = {row["id"]: row for row in self.rows(name)}
        for span in self.spans(name):
            if span["spanId"] not in by_id:
                raise AssertionError(f"{name}: {span['name']} did not arrive")
            yield span, by_id[span["spanId"]]

    def rows(self, name: str) -> list[dict[str, Any]]:
        if name not in self.read:
            raise AssertionError(f"the run {name!r} was not read back; see the set-up failure")
        return self.read[name]

    def merge(self) -> None:
        """Make ClickHouse merge the copies that a resend leaves."""
        for table in ("events_full", "events_core"):
            self.clickhouse(f"OPTIMIZE TABLE {table} FINAL")

    def read_back(self, name: str) -> None:
        """Wait for every span of the run, then keep what the API says."""
        trace_id = self.spans(name)[0]["traceId"]
        wanted = {span["spanId"] for span in self.spans(name)}

        def arrived() -> bool:
            return wanted <= {row["id"] for row in self.observations(trace_id)}

        _until(arrived, ARRIVAL_TIMEOUT_S, f"the {len(wanted)} observations of {name}")
        self.read[name] = self.observations(trace_id)


def _run(argv: list[str], env: dict[str, str] | None = None, timeout: float = 600) -> str:
    done = subprocess.run(
        argv, env=env, capture_output=True, text=True, check=False, timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError(
            f"{' '.join(argv[:4])} ... exited {done.returncode}:\n"
            f"{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done.stdout


def _until(condition: Callable[[], bool], timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"{what}: not there after {timeout:.0f} s")
        time.sleep(1)


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    """The span's scalar attributes; an OTLP/JSON integer is a string."""
    found: dict[str, Any] = {}
    for item in span["attributes"]:
        value = item["value"]
        if "intValue" in value:
            found[item["key"]] = int(value["intValue"])
        elif "stringValue" in value:
            found[item["key"]] = value["stringValue"]
    return found


def _files(folder: Path) -> dict[str, str]:
    """The SHA-256 of every file below *folder*."""
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.rglob("*")) if path.is_file()}


def compare_coexistence(
    capsule: Path, rows: list[dict[str, Any]], trace_id: str, calls: tuple[int, int]
) -> None:
    """Langfuse's *rows* and the *capsule* tell of the same calls, and not of each other."""

    def records(stream: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in (capsule / stream).read_text("utf-8").splitlines()]

    models, tools = records("model-calls.jsonl"), records("tool-calls.jsonl")
    expect((len(models), len(tools)), calls, "number of calls in the capsule (model, tool)")
    expect({row["traceId"] for row in rows}, {trace_id}, "traces of the rows")

    def of_type(kind: str) -> list[dict[str, Any]]:
        return [row for row in rows if row["type"] == kind]

    expect(
        sorted((row["model"], row["level"] == "ERROR",
                (row.get("usageDetails") or {}).get("input", 0),
                (row.get("usageDetails") or {}).get("output", 0))
               for row in of_type("GENERATION")),
        sorted((call["gen_ai.response.model"], call["status"] == "error",
                # The capsule states no count for a call whose provider reported none.
                call.get("gen_ai.usage.input_tokens", 0),
                call.get("gen_ai.usage.output_tokens", 0))
               for call in models),
        "model calls in Langfuse, against the capsule")
    expect(
        sorted((row["name"], row["level"] == "ERROR") for row in of_type("TOOL")),
        sorted((call["tool_name"], call["status"] == "error") for call in tools),
        "tool calls in Langfuse, against the capsule")
    # Nothing links the two records: finding one from the other is for the user to note.
    expect([path.name for path in capsule.rglob("*")
            if path.is_file() and trace_id.encode() in path.read_bytes()], [],
           "Langfuse's trace id in the capsule")
    expect(capsule.name in json.dumps(rows), False, "the capsule's run id in Langfuse")


def compare_arrival(rows: list[dict[str, Any]], spans: list[dict[str, Any]]) -> None:
    """Each span of one run is there once, under its own parent, and nothing else is."""
    sent = sorted((s["spanId"], s["traceId"], s.get("parentSpanId", "")) for s in spans)
    found = sorted(
        (row["id"], row["traceId"], row["parentObservationId"] or "") for row in rows)
    if found != sent:
        raise AssertionError(
            f"{len(found)} observations for {len(sent)} spans; missing "
            f"{sorted(set(sent) - set(found))[:3]}, not sent {sorted(set(found) - set(sent))[:3]}")


def _milliseconds(iso: str) -> int:
    return round(datetime.fromisoformat(iso).timestamp() * 1000)


def _leaves(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """``(dotted path, text)`` of nested metadata, some of which is JSON in a string."""
    if isinstance(value, str) and value[:1] in ("{", "["):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item, path)
    else:
        yield path, str(value)


# -- checks: the server ----------------------------------------------------------


@check("pinned", "the running containers are the pinned images, and Langfuse has the version")
def _(live: Live) -> None:
    expect(live.api("GET", "/api/public/health")["version"], LANGFUSE_VERSION, "version")
    running = {}
    for service in live.compose("ps", "--services").split():
        container = live.compose("ps", "--quiet", service).strip()
        running[service] = _run(
            ["docker", "inspect", "--format", "{{.Config.Image}}", container],
            env=live.docker_env).strip().rpartition("@")[2]
    expect(running, {s: image.rpartition("@")[2] for s, image in IMAGES.items()}, "digests")


@check("wrong-key", "a wrong key is reported as rejected and is not retried")
def _(live: Live) -> None:
    receipt = live.receipt("wrong-key")
    expect([(a["status"], a["http_status"]) for a in receipt["attempts"]],
           [("rejected", 401)], "attempts")
    expect((receipt["outcome"], receipt["possibly_delivered"]), ("rejected", False), "receipt")


@check("answers", "Langfuse refuses bad requests with the answers the offline tests use")
def _(live: Live) -> None:
    compare_answers(live, json.loads(ANSWERS.read_text(encoding="utf-8")))


def compare_answers(live: Live, fixture: dict[str, Any]) -> None:
    """Send every case that has a request. None of them stores anything in Langfuse."""
    expect((fixture["langfuse_version"], fixture["path"]), (LANGFUSE_VERSION, TRACES), "the file")
    pairs = {
        "own": f"{live.project_id}:{live.secret_key}",
        "wrong-key": f"{live.project_id}:sk-" + "lf-" + "0" * 32,
        "other-project": f"a-project-of-someone-else:{live.secret_key}",
    }
    compared = 0
    for case in fixture["cases"]:
        if not (request := case["request"]):
            continue
        pair = base64.b64encode(pairs[request["sign_in"]].encode()).decode()
        connection = http.client.HTTPConnection("127.0.0.1", live.port, timeout=30)
        try:
            connection.request(request["method"], TRACES, request["body"].encode(),
                               {"Authorization": f"Basic {pair}", **request["headers"]})
            answer = connection.getresponse()
            text = answer.read().decode("utf-8", "replace")
        finally:
            connection.close()
        expect(answer.status, case["status"], f"status of {case['id']}")
        expect(json.loads(text), case["body"], f"body of {case['id']}")
        for name, value in case["headers"].items():
            expect(answer.getheader(name), value, f"{name} of {case['id']}")
        compared += 1
    if not compared:
        raise AssertionError("no case has a request, so this checks nothing")


# -- checks: what arrives ----------------------------------------------------------


@check("accepted", "Langfuse's own answer to an export is read as accepted, at the first attempt")
def _(live: Live) -> None:
    expect([(a["status"], a["http_status"]) for a in live.receipt("ok")["attempts"]],
           [("accepted", 200)], "attempts")


@check("run-and-calls", "the run and its model and tool calls arrive, typed, named and nested")
def _(live: Live) -> None:
    kinds = {"invoke_agent": "AGENT", "chat": "GENERATION", "execute_tool": "TOOL"}
    for name, calls in (("ok", (1, 1)), ("fail", (2, 2))):
        types = [row["type"] for row in live.rows(name)]
        expect((types.count("GENERATION"), types.count("TOOL")), calls, f"calls of {name}")
        for span, row in live.pairs(name):
            attributes = _attributes(span)
            kind = kinds.get(attributes.get("gen_ai.operation.name", ""), "SPAN")
            expect(
                (row["type"], row["name"], row["traceId"], row["parentObservationId"]),
                (kind, attributes.get("gen_ai.tool.name", span["name"]), span["traceId"],
                 span.get("parentSpanId")), span["name"])


@check("timings", "start and end times arrive to the millisecond")
def _(live: Live) -> None:
    for name in ("ok", "fail"):
        for span, row in live.pairs(name):
            for end in ("startTime", "endTime"):
                difference = _milliseconds(row[end]) - int(span[f"{end}UnixNano"]) / 1e6
                if abs(difference) > 1:
                    raise AssertionError(f"{span['name']} {end} is {difference:.3f} ms off")
        slept = [_milliseconds(row["endTime"]) - _milliseconds(row["startTime"])
                 for row in live.rows(name) if row["type"] == "GENERATION"]
        if min(slept) < 200:
            raise AssertionError(f"a model call of at least 200 ms shows as {min(slept)} ms")


@check("status", "the failed run and its failed calls are errors, and nothing else is")
def _(live: Live) -> None:
    for name, errors in (("ok", 0), ("fail", 3)):
        for span, row in live.pairs(name):
            status = span.get("status", {})
            expect((row["level"], row["statusMessage"] or ""),
                   ("ERROR" if status else "DEFAULT", status.get("message", "")), span["name"])
        expect(sum(row["level"] == "ERROR" for row in live.rows(name)), errors, f"errors of {name}")


@check("tokens", "model names and token counts arrive, and a call without counts shows none")
def _(live: Live) -> None:
    for name in ("ok", "fail"):
        for span, row in live.pairs(name):
            if row["type"] != "GENERATION":
                continue
            usage = row["usageDetails"] or {}
            if "status" in span:
                expect((row["model"], usage), ("nova-live-broken", {}), "the failed model call")
            else:
                expect((row["model"], usage.get("input"), usage.get("output")),
                       (MODEL, *TOKENS), "the model call")


@check("cost", "Langfuse prices the tokens itself; the exporter sends no cost")
def _(live: Live) -> None:
    wanted = TOKENS[0] * PRICES[0] + TOKENS[1] * PRICES[1]
    for name in ("ok", "fail"):
        for span, row in live.pairs(name):
            sent = [key for key in _attributes(span) if "cost" in key]
            expect(sent, [], "cost attributes sent")
            priced = row["type"] == "GENERATION" and "status" not in span
            if abs((row["totalCost"] or 0) - (wanted if priced else 0)) > 1e-9:
                raise AssertionError(f"{span['name']} costs {row['totalCost']}, not {wanted}")


@check("metadata", "the run id, mapping version and exporter's name arrive as metadata")
def _(live: Live) -> None:
    for name in ("ok", "fail"):
        for span, row in live.pairs(name):
            wanted = {"service.name": "novafabric",
                      "novafabric.mapping_version": _attributes(span)["novafabric.mapping_version"]}
            if row["type"] == "AGENT":
                wanted["gen_ai.agent.id"] = live.capsules[name].name
            leaves = list(_leaves(row["metadata"]))
            for key, value in wanted.items():
                if not any(path.endswith(f".{key}") and text == value for path, text in leaves):
                    raise AssertionError(f"{span['name']}: no {key}={value} in {row['metadata']}")


@check("no-content", "no prompt, completion, tool argument, tool result or token arrives")
def _(live: Live) -> None:
    for stream in ("model-calls.jsonl", "tool-calls.jsonl"):
        if LEAKS[0] not in (live.capsules["fail"] / stream).read_text(encoding="utf-8"):
            raise AssertionError(f"{stream} holds no content, so this checks nothing")
    rows = live.observations()
    text = json.dumps([rows, live.requests])
    expect([leak for leak in LEAKS if leak in text], [], "content in the requests or in Langfuse")
    expect([row["name"] for row in rows if row.get("input") or row.get("output")], [],
           "observations with an input or output")
    for body in LostAnswer.bodies:
        expect([leak for leak in LEAKS if leak.encode() in body], [], "content on the wire")


# -- checks: retry and receipt -----------------------------------------------------


@check("server-down", "while Langfuse is down, three attempts fail and the receipt says so")
def _(live: Live) -> None:
    receipt = live.receipt("down")
    expect([a["status"] for a in receipt["attempts"]], ["unreachable"] * 3, "attempts")
    expect((receipt["outcome"], receipt["possibly_delivered"], receipt["possibly_duplicated"]),
           ("unreachable", False, False), "receipt")
    expect(live.rows_while_down, 0, "observations before the second export")


@check("retry-after-down", "sent again once Langfuse is back, the run is there once, not twice")
def _(live: Live) -> None:
    expect(live.receipt("fail")["outcome"], "accepted", "outcome")
    sent = len(live.spans("fail"))
    expect((len(live.rows("fail")), live.stored_rows("fail")), (sent, sent),
           "rows in the API and in the table")


@check("lost-answer", "a resend after a lost answer is one trace, and one row per call once merged")
def _(live: Live) -> None:
    receipt = live.receipt("lost")
    expect([a["status"] for a in receipt["attempts"]], ["unconfirmed", "accepted"], "attempts")
    expect((receipt["possibly_delivered"], receipt["possibly_duplicated"]), (True, True), "receipt")
    first, second = LostAnswer.bodies
    expect(first == second, True, "the same bytes were sent twice")
    sent = {span["spanId"] for span in live.spans("lost")}
    # Merging is stopped, so that both copies are seen to arrive.
    _until(lambda: live.stored_rows("lost") == 2 * len(sent), ARRIVAL_TIMEOUT_S, "both copies")
    trace_id = live.spans("lost")[0]["traceId"]
    before = live.observations(trace_id)
    expect({row["id"] for row in before}, sent, "observations before the merge")
    print(f"NOTE  lost-answer: before ClickHouse merges the copies, the API lists {len(before)} "
          f"rows for {len(sent)} calls", flush=True)
    for table in ("events_full", "events_core"):
        live.clickhouse(f"SYSTEM START MERGES {table}")
        live.clickhouse(f"OPTIMIZE TABLE {table} FINAL")
    after = live.observations(trace_id)
    expect(sorted(row["id"] for row in after), sorted(sent), "observations after the merge")


@check("one-trace-per-run", "the project holds one trace with one root per run, and nothing else")
def _(live: Live) -> None:
    rows = live.observations()
    wanted = {live.spans(name)[0]["traceId"] for name in ("ok", "fail", "lost")}
    expect({row["traceId"] for row in rows}, wanted, "traces")
    expect(sorted(row["traceId"] for row in rows if not row["parentObservationId"]),
           sorted(wanted), "roots")


@check("receipts", "each receipt names the run, the request, the destination and the span count")
def _(live: Live) -> None:
    for result, capsule in (("ok", "ok"), ("down", "fail"), ("fail", "fail"), ("lost", "lost")):
        receipt = live.receipt(result)
        expect(
            {key: receipt[key] for key in
             ("run_id", "request_sha256", "spans_sent", "rejected_spans", "seal_status")},
            {"run_id": live.capsules[capsule].name, "rejected_spans": 0, "seal_status": "valid",
             "request_sha256": live.requests[capsule]["sha256"],
             "spans_sent": len(live.spans(capsule))}, f"receipt of {result}")
        if result in ("ok", "down", "fail"):
            expect(receipt["destination"], live.url, "destination")
        if result != "down":
            expect(len({row["id"] for row in live.rows(capsule)}), receipt["spans_sent"],
                   f"observations of {capsule}")
    expect(hashlib.sha256(LostAnswer.bodies[0]).hexdigest(), live.receipt("lost")["request_sha256"],
           "digest of the bytes on the wire")
    files = list((live.work / "receipts").iterdir())
    expect(len(files), len(live.results), "receipts")
    for file in files:
        text = file.read_text(encoding="utf-8")
        expect([s for s in (*LEAKS, live.secret_key) if s in text], [], f"secrets in {file.name}")


# -- check: the way back ---------------------------------------------------------


# Last, because it adds a trace with content to the project.
@check("prompt-link", "a run of Langfuse's own SDK, imported, states the prompt version it used")
def _(live: Live) -> None:
    Recorder.upstream_port = live.port
    env = {**live.env, **CONTENT, "NOVA_LIVE_MODEL_URL": _serve(ModelStandIn),
           "LANGFUSE_BASE_URL": _serve(Recorder), "LANGFUSE_PUBLIC_KEY": live.public_key,
           "LANGFUSE_SECRET_KEY": live.secret_key}
    used = json.loads(_run([live.sdk_python, str(HERE / "prompt.py")], env=env))
    expect(used["version"], 2, "the version the label gave when the run started")
    live.sdk_trace_id = used["trace_id"]
    linked = [(used["name"], 2)] * 2

    def in_langfuse() -> list[tuple[str, int]]:
        return [(row["promptName"], row["promptVersion"])
                for row in live.observations(used["trace_id"]) if row["type"] == "GENERATION"]

    _until(lambda: len(in_langfuse()) == 2, ARRIVAL_TIMEOUT_S, "the SDK's generations")
    expect(in_langfuse(), linked, "the prompt Langfuse links to them")

    files = []
    for number, body in enumerate(Recorder.exports):
        files.append(live.work / f"sdk-export-{number}.pb")
        files[-1].write_bytes(body)
    runs = json.loads(_run(
        [live.python, str(HERE / "ingest.py"), str(live.work / "imported"), *map(str, files)],
        env=live.env))
    for run in runs:
        expect(run["producers"], [f"langfuse-sdk@{SDK_VERSION}"], "the sender in the export")
    calls = [call for run in runs for call in run["calls"]]
    prefix = "langfuse.observation.prompt"
    stated = [call.get("otlp.unmapped", {}) for call in calls]
    expect([(s.get(f"{prefix}.name"), s.get(f"{prefix}.version")) for s in stated], linked,
           "the prompt the imported calls state")
    expect([(c.get("gen_ai.usage.input_tokens"), c.get("gen_ai.usage.output_tokens"))
            for c in calls], [TOKENS] * 2, "tokens of the imported calls")
    for path in (live.work / "imported").rglob("*"):
        data = path.read_bytes() if path.is_file() else b""
        expect([leak for leak in LEAKS if leak.encode() in data], [], f"content in {path.name}")
        if path.name in ("assets.jsonl", "lineage.jsonl"):
            expect(used["name"].encode() in data, False, f"the stated prompt is in {path.name}")


# -- check: prompts a captured run recorded ----------------------------------------


@check("prompt-record", "a captured run records the prompt versions it loaded, by their digests")
def _(live: Live) -> None:
    env = {**live.env, "LANGFUSE_BASE_URL": live.url, "LANGFUSE_PUBLIC_KEY": live.public_key,
           "LANGFUSE_SECRET_KEY": live.secret_key,
           "NOVA_LIVE_SKILL_FILE": str(live.work / "SKILL.md")}
    root = live.work / "capsules" / "prompt-record"
    _run([live.both_nova, "capture", "--output-dir", str(root), "--",
          live.both_python, str(HERE / "record_prompt.py")], env=env, timeout=180)
    (manifest,) = root.glob("*/capsule.yaml")
    capsule = manifest.parent

    def held(name: str, **query: str) -> dict[str, Any]:
        path = f"/api/public/v2/prompts/{urllib.parse.quote(name, safe='')}"
        answer = live.api("GET", f"{path}?{urllib.parse.urlencode(query)}")
        assert isinstance(answer, dict)
        return answer

    def digest(body: object) -> str:
        text = body if isinstance(body, str) else json.dumps(
            body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

    lines = [json.loads(line) for line in
             (capsule / "assets.jsonl").read_text(encoding="utf-8").splitlines()]
    expect(len(lines), 4, "asset lines: the text prompt, the skill, the chat prompt, the fallback")
    text_line, skill_line, chat_line, fallback_line = lines
    stored = held("nova-live/skills/inspect", version="2")
    for line in (text_line, skill_line):
        used = line["resolution"]
        expect((used["resolved_version"], used["resolved_label"]), ("2", "production"),
               "version and label when the run loaded it")
        expect(used["resolved_content_hash"], digest(stored["prompt"]),
               "digest of the text Langfuse holds for that version")
        expect(line["fetch_source"], "sdk_object", "fetch source")
    expect(skill_line["skill_check"]["status"], "match", "the skill file against the prompt")
    expect("skill_check" in text_line, False, "a loaded prompt is not a read skill file")
    expect(held("nova-live/skills/inspect", label="production")["version"], 3,
           "the label moved after the run")
    chat = chat_line["resolution"]
    expect(chat["resolved_version"], "1", "chat prompt version")
    api_messages = [{"role": m["role"], "content": m["content"]}
                    for m in held("nova-live/inspect-chat", version="1")["prompt"]]
    print(f"NOTE  prompt-record: the chat digest "
          f"{'equals' if chat['resolved_content_hash'] == digest(api_messages) else 'differs from'}"
          " that of the role and content of the API's messages", flush=True)
    expect((fallback_line["resolved_version"], fallback_line["fetch_source"]),
           ("unknown", "sdk_fallback"), "a fallback is no registry version")
    for path in capsule.rglob("*"):
        data = path.read_bytes() if path.is_file() else b""
        expect([text for text in (b"inspect {{target}}", b"Fallback text.") if text in data], [],
               f"prompt text in {path.name}")
    for command in ("verify", "validate"):
        _run([live.both_nova, command, str(capsule)], env=live.env)


# -- check: the observations reader ------------------------------------------------


@check("import", "traces read through the observations API are imported, without their content")
def _(live: Live) -> None:
    def read(trace_id: str, secret_key: str | None = None, **options: object) -> dict[str, Any]:
        env = {**live.env, "LANGFUSE_PUBLIC_KEY": live.public_key,
               "LANGFUSE_SECRET_KEY": secret_key or live.secret_key}
        return dict(json.loads(_run(
            [live.python, str(HERE / "read_trace.py"), str(live.work / "read"), live.url,
             trace_id, json.dumps(options)], env=env)))

    def usage(row: dict[str, Any], side: str) -> int | None:
        value = (row.get("usageDetails") or {}).get(side)
        return None if value is None else int(value)

    for name, status in (("ok", "success"), ("fail", "partial")):
        rows, trace_id = live.rows(name), live.spans(name)[0]["traceId"]
        sent = sorted(span["spanId"] for span in live.spans(name))
        found = read(trace_id)
        expect(
            (found["code"], found["incomplete"], found["ids"], found["project_id"],
             found["status"], found["unsealed_reason"], found["producers"]),
            (None, [], sent, live.project_id, status, None, ["novafabric-langfuse-import"]),
            f"the read of {name}")
        expect("span_error" in found["reasons"], name == "fail", f"reasons of {name}")
        expect(
            sorted(((c.get("gen_ai.request.model"), c.get("gen_ai.usage.input_tokens"),
                     c.get("gen_ai.usage.output_tokens"), c["status"])
                    for c in found["model-calls"]), key=str),
            sorted(((row["model"], usage(row, "input"), usage(row, "output"),
                     "error" if row["level"] == "ERROR" else "success")
                    for row in rows if row["type"] == "GENERATION"), key=str),
            f"model calls of {name}")
        expect(
            sorted((c["tool_name"], c["status"] == "error") for c in found["tool-calls"]),
            sorted((row["name"], row["level"] == "ERROR") for row in rows if row["type"] == "TOOL"),
            f"tool calls of {name}")
        # One observation a page: every page is followed and nothing changes.
        paged = read(trace_id, page_size=1)
        expect((paged["incomplete"], paged["ids"], paged["status"]), ([], sent, status),
               f"{name}, one observation a page")
        if paged["pages"] < len(sent):
            raise AssertionError(f"{paged['pages']} pages for {len(sent)} observations")

    # A successful run of which only a part was read must not count as successful.
    ok = live.spans("ok")[0]["traceId"]
    part = read(ok, page_size=1, max_pages=1)
    expect((part["incomplete"], len(part["ids"]), part["status"]),
           (["langfuse_page_limit"], 1, "partial"), "a read cut after one page")
    expect("langfuse_page_limit" in part["reasons"], True, "the reason on the run")

    expect(read(ok, secret_key="sk-" + "lf-" + "0" * 32), {"code": "auth_refused"}, "a wrong key")
    expect(read("0" * 32), {"code": "no_observations"}, "a trace that does not exist")
    expect(read(ok, project_id="someone-else"), {"code": "project_mismatch"}, "another project")

    # The SDK's trace holds prompts and completions in Langfuse.
    stored = json.dumps([(row.get("input"), row.get("output"))
                         for row in live.observations(live.sdk_trace_id)])
    expect(all(leak in stored for leak in LEAKS), True, "the trace holds no content to leave out")
    found = read(live.sdk_trace_id)
    expect((found["code"], found["incomplete"], len(found["model-calls"])), (None, [], 2),
           "the read of the SDK's trace")
    held = [json.dumps(found).encode()]
    held += [path.read_bytes() for path in (live.work / "read").rglob("*") if path.is_file()]
    for secret in (*LEAKS, live.secret_key, live.public_key):
        expect(any(secret.encode() in data for data in held), False,
               "content or a key in what the reader kept")
    print(f"NOTE  import: the SDK's trace: {len(found['ids'])} observations, run "
          f"{found['status']}, reasons {found['reasons']}", flush=True)


# -- check: the correlation receipt ------------------------------------------------


@check("correlate", "traces read from Langfuse are correlated with their capsules, and no other")
def _(live: Live) -> None:
    env = {**live.env, "LANGFUSE_PUBLIC_KEY": live.public_key,
           "LANGFUSE_SECRET_KEY": live.secret_key}

    def correlate(trace_id: str, *capsules: Path, **options: object) -> dict[str, Any]:
        wanted = {"trace_id": trace_id, "capsules": [str(c) for c in capsules], **options}
        return dict(json.loads(_run(
            [live.python, str(HERE / "correlate.py"), live.url, json.dumps(wanted)], env=env)))

    def of(report: dict[str, Any], trace_id: str) -> dict[str, Any]:
        (found,) = [c for c in report["correlations"] if c["trace_id"] == trace_id]
        return dict(found)

    capsules = {name: live.capsules[name] for name in ("ok", "fail")}
    before = {str(p): p.read_bytes() for c in capsules.values() for p in c.rglob("*")
              if p.is_file()}
    traces = {name: live.spans(name)[0]["traceId"] for name in capsules}
    for name, capsule in capsules.items():
        found = of(correlate(traces[name], capsule), traces[name])
        expect((found["state"], found["basis"], found["observations_missing"],
                found["observations_unexpected"]), ("linked", "derived_id", 0, 0),
               f"the exported run {name}")
        expect(found["observations_seen"], len(live.spans(name)), f"observations of {name}")
    # Read again it is the same receipt; one page of it is only a part.
    first = of(correlate(traces["ok"], capsules["ok"]), traces["ok"])
    expect(of(correlate(traces["ok"], capsules["ok"], page_size=1), traces["ok"]), first,
           "the receipt of a second read, one observation a page")
    part = of(correlate(traces["ok"], capsules["ok"], page_size=1, max_pages=1), traces["ok"])
    expect((part["state"], part["observations_seen"]), ("partial", 1), "a read of one page")
    # Another run's capsule is not this trace's.
    report = correlate(traces["ok"], capsules["fail"])
    expect((of(report, traces["ok"])["state"], of(report, traces["fail"])["state"]),
           ("orphaned", "pending"), "the trace of one run and the capsule of another")
    expect({str(p): p.read_bytes() for c in capsules.values() for p in c.rglob("*")
            if p.is_file()}, before, "files of the capsules")

    # The SDK's trace: its own ids, kept by the import because it was asked to.
    exports = [str(path) for path in sorted(live.work.glob("sdk-export-*.pb"))]
    report = correlate(live.sdk_trace_id, imports=exports, into=str(live.work / "correlated"))
    found = of(report, live.sdk_trace_id)
    expect(found["source"], live.url, "the server of the sighting")
    held = len(found["capsules"])
    expect(held > 0, True, "an imported capsule claims the trace")
    expect(found["state"], "linked" if held == 1 else "ambiguous", f"with {held} imports of it")
    expect({c["basis"] for c in found["capsules"]}, {"preserved_id"}, "how they claim it")
    print(f"NOTE  correlate: the SDK's trace of {found['observations_seen']} observations is "
          f"{found['state']} with {held} imported capsules", flush=True)


# -- check: scores -----------------------------------------------------------------


@check("scores", "scores made in Langfuse, exported and imported, are the same, once, unverified")
def _(live: Live) -> None:
    trace_id = live.spans("ok")[0]["traceId"]
    tool = next(span for span in live.spans("ok")
                if _attributes(span).get("gen_ai.operation.name") == "execute_tool")
    on_tool = {"observationId": tool["spanId"]}
    # id, type, value, target, comment
    made: list[tuple[str, str, float | str, dict[str, str], str | None]] = [
        ("numeric", "NUMERIC", 0.25, {}, SCORE_COMMENT),
        ("numeric-observation", "NUMERIC", 3, on_tool, None),
        ("categorical", "CATEGORICAL", "polite", {}, None),
        ("boolean-true", "BOOLEAN", 1, on_tool, SCORE_COMMENT),
        ("boolean-false", "BOOLEAN", 0, {}, None),
        ("changed", "NUMERIC", 0.1, {}, None),
        ("deleted", "NUMERIC", 0.5, {}, None),
    ]

    def create(name: str, kind: str, value: float | str, target: dict[str, str],
               comment: str | None) -> None:
        # The time is fixed, so that a run over midnight does not store a change apart.
        body = {"id": f"score-{name}", "name": name, "dataType": kind, "value": value,
                "traceId": trace_id, "timestamp": SCORE_TIME, **target}
        live.api("POST", "/api/public/scores", body | ({"comment": comment} if comment else {}))

    def page(**query: str) -> bytes:
        query |= {"traceId": trace_id}
        path = "/api/public/v3/scores?" + urllib.parse.urlencode(query)
        return live.raw("GET", path, key_pair=True)

    def listed() -> dict[str, Any]:
        return {row["name"]: row["value"] for row in json.loads(page(limit="100"))["data"]}

    for score in made:
        create(*score)
    # v3 answers a boolean score with a JSON boolean.
    values: dict[str, Any] = {
        name: bool(value) if kind == "BOOLEAN" else value for name, kind, value, _, _ in made}
    _until(lambda: listed() == values, ARRIVAL_TIMEOUT_S, "the created scores")
    create("changed", "NUMERIC", 0.9, {}, None)
    values["changed"] = 0.9
    _until(lambda: listed() == values, ARRIVAL_TIMEOUT_S, "the changed score")
    live.api("DELETE", "/api/public/scores/score-deleted")
    del values["deleted"]
    _until(lambda: listed() == values, ARRIVAL_TIMEOUT_S, "the deletion of a score")

    export = live.work / "langfuse-scores.json"  # the bytes Langfuse answered, unchanged
    export.write_bytes(page(limit="100", fields="details,subject"))
    text = export.read_text(encoding="utf-8")
    expect(text.count(SCORE_COMMENT), 2, "comments in the export")
    # It may be kept as a test file, so nothing of this machine may be in it.
    private = (live.secret_key, live.public_key, "://", "127.0.0.1", str(live.work))
    expect([word for word in private if word in text], [], "keys, addresses or paths in the export")
    core, first = live.work / "scores-core.json", live.work / "scores-first-page.json"
    core.write_bytes(page(limit="100"))
    first.write_bytes(page(limit="2", fields="subject"))

    before = _files(live.capsules["ok"])
    found = json.loads(_run(
        [live.python, str(HERE / "scores.py"), str(live.capsules["ok"]), trace_id,
         tool["spanId"], str(export), str(core), str(first)], env=live.env))
    expect(found["unmapped"], [], "scores that were not mapped")
    wanted = {
        f"score-{name}": [name, values[name], kind.lower(), "span" if target else "capsule",
                          found["subjects"]["observation" if target else "trace"],
                          f"langfuse:score-{name}", datetime.fromisoformat(SCORE_TIME).isoformat(),
                          comment is not None]
        for name, kind, _, target, comment in made if name in values}
    expect(found["mapped"], wanted, "the mapped scores")
    for attempt, status in zip(found["imports"], ("imported", "already_imported"), strict=True):
        expect(attempt["items"], {key: [status, "imported_unverified"] for key in wanted}, status)
        expect(attempt["log"], {key: row[:7] for key, row in wanted.items()}, "the score log")
        expect(attempt["lines"], len(wanted), "records in the score log")
    expect(found["core_only"], ["no_target"] * len(wanted), "an export without fields=subject")
    expect(found["first_page"], [2, True], "a first page: records, and that it says more follow")
    expect(_files(live.capsules["ok"]), before, "the files of the sealed capsule")
    for path in (live.work / "nova-home" / "scores").rglob("*"):
        if path.is_file():
            expect(SCORE_COMMENT.encode() in path.read_bytes(), False, f"a comment in {path.name}")


# -- check: both tools on one run ----------------------------------------------------


@check("coexist", "an agent traced by Langfuse's SDK under nova capture: a trace and a capsule")
def _(live: Live) -> None:
    model_url = _serve(ModelStandIn)

    def verified(capsule: Path) -> None:
        for command in (["verify"], ["validate"], ["replay", "--mode", "forensic",
                        "--output-dir", str(live.work / "replays" / capsule.name)]):
            _run([live.both_nova, *command, str(capsule)], env=live.env)
        keys = (live.secret_key.encode(), live.public_key.encode())
        expect([path.name for path in capsule.rglob("*")
                if path.is_file() and any(key in path.read_bytes() for key in keys)], [],
               "files of the capsule with a Langfuse key")

    for mode, calls in (("ok", (1, 1)), ("fail", (2, 2))):
        capsule, trace_id = live.capture_coexist(f"coexist-{mode}", mode, live.url, model_url)
        wanted = sum(calls) + 1  # and the agent's own observation

        def arrived(trace_id: str = trace_id, wanted: int = wanted) -> bool:
            return len(live.observations(trace_id)) >= wanted

        _until(arrived, ARRIVAL_TIMEOUT_S, f"the trace of the {mode} run")
        rows = live.observations(trace_id)
        compare_coexistence(capsule, rows, trace_id, calls)
        verified(capsule)
        print(f"NOTE  coexist: {mode}: trace {trace_id} has {len(rows)} observations; "
              f"capsule {capsule.name} verifies; view {live.url}/project/{live.project_id}"
              f"/traces/{trace_id}", flush=True)

    # Langfuse cannot be reached: the capsule is made and verifies all the same.
    nowhere = f"http://127.0.0.1:{_free_port()}"
    capsule, _ = live.capture_coexist("coexist-offline", "fail", nowhere, model_url)
    expect(len((capsule / "model-calls.jsonl").read_text("utf-8").splitlines()), 2,
           "model calls captured without Langfuse")
    verified(capsule)


# -- check: two projects -------------------------------------------------------------


# After the checks that look at the whole project: it restarts Langfuse's web container and
# adds a project.
@check("two-projects", "a key of another project is refused, and the scores of two are not mixed")
def _(live: Live) -> None:
    trace_id = live.spans("ok")[0]["traceId"]
    wanted = {span["spanId"] for span in live.spans("ok")}

    def ids() -> list[str]:
        return sorted(row["id"] for row in live.observations(trace_id))

    def attempts(result: str) -> list[tuple[str, int]]:
        return [(a["status"], a["http_status"]) for a in live.receipt(result)["attempts"]]

    mine = ids()
    everything = len(live.observations())
    other = live.second_project()

    # Our id with their key: refused once, not retried, and nothing arrives anywhere.
    live.send("foreign-key", "ok", live.url, secret_key=other.secret_key, basic=True)
    expect(attempts("foreign-key"), [("rejected", 403)], "attempts with a key of another project")
    expect(live.receipt("foreign-key")["possibly_delivered"], False, "possibly delivered")

    # The same run in both projects: the same ids, apart.
    with live.signed_in_as(other):
        expect(live.observations(), [], "observations in the new project")
        live.send("other-project", "ok", live.url, basic=True)
        expect(attempts("other-project"), [("accepted", 200)], "attempts with their own key")
        _until(lambda: set(ids()) == wanted, ARRIVAL_TIMEOUT_S, "the run in the other project")
    expect(ids(), mine, "the observations of the run in the first project")

    # What the guide warns of: beside a project's key, the project id header does nothing.
    live.send("foreign-header", "fail", live.url, secret_key=other.secret_key)
    expect(attempts("foreign-header"), [("accepted", 200)], "attempts with only the header wrong")
    with live.signed_in_as(other):
        failed = {span["spanId"] for span in live.spans("fail")}
        _until(lambda: failed <= {row["id"] for row in live.observations()}, ARRIVAL_TIMEOUT_S,
               "the run in the project of the key")
    expect(len(live.observations()), everything, "observations in the first project")

    # The same score id in both, on the same trace, with another value.
    def scores() -> list[dict[str, Any]]:
        rows = live.api("GET", "/api/public/v3/scores?limit=100&fields=details,subject&traceId="
                        + trace_id)["data"]
        return [row for row in rows if row["name"] == "two-projects"]

    files = []
    for project, value in ((live, 0.25), (other, 0.75)):
        with live.signed_in_as(project):
            live.api("POST", "/api/public/scores", {
                "id": "score-two-projects", "name": "two-projects", "dataType": "NUMERIC",
                "value": value, "traceId": trace_id, "timestamp": SCORE_TIME})
            _until(lambda: len(scores()) == 1, ARRIVAL_TIMEOUT_S, "the score")
            files.append(live.work / f"scores-of-{live.project_id}.json")
            files[-1].write_text(json.dumps(scores()), encoding="utf-8")
    both = live.work / "scores-of-both.json"
    both.write_text(json.dumps([row for file in files for row in json.loads(file.read_text())]),
                    encoding="utf-8")
    found = json.loads(_run(
        [live.python, str(HERE / "projects.py"), str(live.capsules["ok"]), trace_id,
         live.project_id, str(both), *map(str, files)], env=live.env))
    refused = "the scores are of more than one Langfuse project; name yours with project_id"
    expect(found["unnamed"], refused, "a file of both projects")
    expect(found["named"], [
        {"values": [0.25], "refused": ["other_project"]},
        {"values": [0.25], "refused": []},
        {"values": [], "refused": ["other_project"]},
    ], "both, ours and theirs, with our project named")
    for file in (live.work / "receipts").iterdir():
        text = file.read_text(encoding="utf-8")
        expect([key for key in (live.secret_key, other.secret_key) if key in text], [],
               f"keys in {file.name}")


# -- checks: many at once, many calls, deletion ------------------------------------

# Last: they add traces to the project, and the checks above count them.


@check("concurrent-export", "runs sent at once, one of them more than once, arrive whole and apart")
def _(live: Live) -> None:
    model_url = _serve(InstantStandIn)
    names = [f"parallel-{number}" for number in range(PARALLEL_RUNS)]
    for name in names:
        live.capture(name, "ok", None, model_url)
    sends = {name: name for name in names}
    sends |= {f"{names[0]}-again-{number}": names[0] for number in range(RESENDS)}
    with ThreadPoolExecutor(len(sends)) as pool:
        list(pool.map(lambda item: live.send(item[0], item[1], live.url), sends.items()))
    for result, name in sends.items():
        receipt = live.receipt(result)
        expect(
            (receipt["outcome"], receipt["run_id"], receipt["request_sha256"]),
            ("accepted", live.capsules[name].name, live.requests[name]["sha256"]),
            f"receipt of {result}")
    expect(len({live.spans(name)[0]["traceId"] for name in names}), PARALLEL_RUNS, "traces")
    for name in names:
        live.read_back(name)
    time.sleep(15)  # Langfuse's worker writes in batches: let the last copies arrive
    live.merge()
    for name in names:
        compare_arrival(live.observations(live.spans(name)[0]["traceId"]), live.spans(name))
    print(f"NOTE  concurrent-export: {len(sends)} exports of {len(names)} runs at once", flush=True)


@check("fan-out", f"a run of {FAN_OUT_CALLS:,} model calls arrives whole, each under the one root")
def _(live: Live) -> None:
    live.capture("fan-out", "ok", None, _serve(InstantStandIn), program=(
        "workload.py", str(FAN_OUT_CALLS), "plain", str(live.work / "times.json")))
    spans = live.spans("fan-out")
    expect(len(spans), FAN_OUT_CALLS + 1, "spans of the run")
    expect(sum("parentSpanId" not in span for span in spans), 1, "roots of the run")
    live.send("fan-out", "fan-out", live.url)
    expect(live.receipt("fan-out")["outcome"], "accepted", "outcome")
    live.read_back("fan-out")
    compare_arrival(live.rows("fan-out"), spans)


@check("deletion", "a trace deleted in Langfuse leaves the capsule whole; sent again it is back")
def _(live: Live) -> None:
    live.capture("deleted", "ok", None, _serve(InstantStandIn))
    capsule, spans = live.capsules["deleted"], live.spans("deleted")
    trace_id = spans[0]["traceId"]
    live.send("deleted", "deleted", live.url)
    live.read_back("deleted")
    before = _files(capsule)
    began = time.monotonic()
    live.raw("DELETE", f"/api/public/traces/{trace_id}", key_pair=True)
    _until(lambda: not live.observations(trace_id), DELETION_TIMEOUT_S, "the deletion of the trace")
    print(f"NOTE  deletion: gone from the API after {time.monotonic() - began:.0f} s", flush=True)
    expect(_files(capsule), before, "the files of the capsule")
    _run([live.nova, "verify", str(capsule)], env=live.env)
    expect(live.receipt("deleted")["outcome"], "accepted", "the receipt, which is not changed")

    live.send("deleted-again", "deleted", live.url)
    expect(live.receipt("deleted-again")["outcome"], "accepted", "outcome of the second export")
    live.read_back("deleted")
    # Nothing that NovaFabric removes here is removed there.
    shutil.rmtree(capsule)
    time.sleep(15)
    live.merge()
    compare_arrival(live.observations(trace_id), spans)


# ------------------------------------------------------------------------------


def prepare(live: Live) -> None:
    for name in ("home", "nova-home", "receipts", "capsules"):
        (live.work / name).mkdir()
    _run([live.nova, "seal", "init"], env=live.env)
    model_url = _serve(ModelStandIn)
    live.capture("ok", "ok", None, model_url)
    # At this level the capsule also holds the tool's arguments and result.
    live.capture("fail", "fail", "forensic", model_url)
    live.capture("lost", "ok", None, model_url)


def drive(live: Live) -> None:
    """Define a price, then export every run: plainly, across an outage, and losing an answer."""
    live.api("POST", "/api/public/models", {
        "modelName": MODEL, "matchPattern": f"(?i)^{MODEL}$", "unit": "TOKENS",
        "inputPrice": PRICES[0], "outputPrice": PRICES[1]})
    live.send("wrong-key", "ok", live.url, secret_key="sk-" + "lf-" + secrets.token_hex(16))
    live.send("ok", "ok", live.url)
    live.read_back("ok")

    live.compose("stop", "langfuse-web")
    live.send("down", "fail", live.url)
    live.compose("start", "langfuse-web")
    live.wait_until_ready()
    live.rows_while_down = len(live.observations(live.spans("fail")[0]["traceId"]))
    live.send("fail", "fail", live.url)
    live.read_back("fail")

    for table in ("events_full", "events_core"):
        live.clickhouse(f"SYSTEM STOP MERGES {table}")
    LostAnswer.upstream_port = live.port
    live.send("lost", "lost", _serve(LostAnswer))
    live.read_back("lost")


def _refusal() -> str | None:
    """Why this machine cannot run the stack, if it cannot."""
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    if memory < MIN_MEMORY_GIB:
        return f"the stack needs a machine with 16 GiB of memory; this one has {memory:.1f} GiB"
    try:
        version = _run(["docker", "compose", "version", "--short"], timeout=30).strip()
        containers = _run(["docker", "ps", "--all", "--quiet", "--filter",
                           f"label=com.docker.compose.project={PROJECT}"], timeout=30)
        volumes = _run(["docker", "volume", "ls", "--quiet", "--filter",
                        f"label=com.docker.compose.project={PROJECT}"], timeout=30)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return f"Docker with the compose plugin is needed: {exc}"
    if tuple(int(part) for part in version.lstrip("v").split("-")[0].split(".")[:3]) < (2, 24, 4):
        return f"Docker Compose 2.24.4 or later is needed, not {version}"  # for !override
    if containers or volumes:
        return (f"the compose project {PROJECT} already exists here; if it is left over from this "
                f"script, remove it with: docker compose --project-name {PROJECT} down --volumes")
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-langfuse-live",
                        help="new or empty folder for everything this writes")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    if refusal := _refusal():
        parser.error(refusal)
    work.mkdir(parents=True, exist_ok=True)
    # So that a `kill` also removes the containers.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    live = Live(work)
    began = time.monotonic()
    failed = 0
    try:
        steps: list[tuple[str, Callable[[], None]]] = [
            ("install", lambda: live.install(args.nova_wheel)),
            ("capture", lambda: prepare(live)),
            ("configure", live.configure),
            ("start Langfuse", live.start),
            ("export", lambda: drive(live)),
        ]
        for step, action in steps:
            print(f"... {step} ({time.monotonic() - began:.0f} s)", flush=True)
            try:
                action()
            except Exception:
                failed += 1
                print(f"FAIL  set-up: {step}\n{traceback.format_exc()}", flush=True)
                if step != "export":
                    print(f"FAIL: set-up failed, no check was run; everything is in {work}")
                    return 1
                # Some exports may have worked: each check says what it could not find.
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
