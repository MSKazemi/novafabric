#!/usr/bin/env python3
"""Check ``novafabric-airflow`` and ``examples/airflow-dag`` on a real Airflow 3.

The join to MLflow runs is checked on a real MLflow server.

Prints ``PASS`` or ``FAIL`` per check and exits 1 on any ``FAIL``. Run it on a
throwaway machine: it installs Airflow and MLflow into virtual environments and starts
``airflow standalone`` and ``mlflow server``, open to anyone who can reach this
machine's loopback.

The network is needed for the installation only. Afterwards the HTTP proxy
variables point at a closed port, so that a client that honours them cannot
leave the machine. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "integrations" / "airflow" / "src"))

from novafabric_airflow import completeness, lineage, mlflow_join, receipts  # noqa: E402
from novafabric_airflow.versions import TESTED_AIRFLOW as AIRFLOW_VERSION  # noqa: E402

MLFLOW_VERSION = "3.19.0"
NOVA_SIDE = REPO / "integrations" / "mlflow" / "live" / "nova_side.py"
CONSTRAINTS = (
    "https://raw.githubusercontent.com/apache/airflow/"
    f"constraints-{AIRFLOW_VERSION}/constraints-{sys.version_info[0]}.{sys.version_info[1]}.txt"
)
# Made up, and in two pieces so that no secret scanner reports this file.
FAKE_TOKEN = "sk-" + "ant-" + "A1b2C3d4" * 5
CONF_TOKEN = "glpat-" + "aB3dE5gH7jK9mN1pQ2rS"
CONNECTION_PASSWORD = "Pw" + "9xK2mQ7vL4"
SECRET_RUN_ID = "rerun-" + "ghp" + "_" + "a1B2" * 9
ENVIRONMENTS = ("nova-venv", "airflow-venv", "mlflow-venv")
#: What the version matrix names, and the environment each is read from.
VERSIONS = {
    "airflow-venv": (
        "apache-airflow", "apache-airflow-task-sdk", "apache-airflow-providers-standard",
        "apache-airflow-providers-openlineage", "novafabric-airflow",
    ),
    "nova-venv": ("novafabric",),
    "mlflow-venv": ("mlflow",),
}
DAGS = ("nova_live_operators", "nova_live_interrupt", "nova_live_gate", "nova_live_archive",
        "nova_live_daily", "nova_live_security", "novafabric_synthetic_agent")
#: A capsule root in memory, for the case that may never be called archived.
MEMORY_DISK = Path("/dev/shm")
START_TIMEOUT_S = 240
RUN_TIMEOUT_S = 420

CHECKS: list[tuple[str, str, Callable[[Live], None]]] = []


def check(name: str, text: str) -> Callable[[Callable[[Live], None]], Callable[[Live], None]]:
    def add(function: Callable[[Live], None]) -> Callable[[Live], None]:
        CHECKS.append((name, text, function))
        return function

    return add


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        raise AssertionError(f"{what}: expected {wanted!r}, got {actual!r}")


class Live:
    """The environments, the running Airflow and the DAG runs."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.root = work / "evidence"
        self.nova = str(work / "nova-venv" / "bin" / "nova")
        self.nova_python = str(work / "nova-venv" / "bin" / "python")
        self.airflow = str(work / "airflow-venv" / "bin" / "airflow")
        self.airflow_python = str(work / "airflow-venv" / "bin" / "python")
        self.ca = str(work / "nova-home" / "keys" / "novaseal" / "ca.crt.pem")
        self.mlflow_python = str(work / "mlflow-venv" / "bin" / "python")
        self.port, self.mlflow_port = _free_ports()
        self.api = f"http://127.0.0.1:{self.port}"
        self.mlflow_url = f"http://127.0.0.1:{self.mlflow_port}"
        self.mlflow: subprocess.Popen[bytes] | None = None
        self.experiment = ""
        self.mlflow_receipts: list[dict[str, Any]] = []
        self.token: str | None = None
        self.runs: dict[str, str] = {}
        self.server: subprocess.Popen[bytes] | None = None
        self.volatile: Path | None = None
        self.env = self._environment()

    def _environment(self) -> dict[str, str]:
        closed = "http://127.0.0.1:9"
        # Nothing of the caller's Airflow or NovaFabric settings may leak in.
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("AIRFLOW", "NOVA", "PYTHON", "OPENLINEAGE"))}
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            env[name] = env[name.upper()] = closed
        env["no_proxy"] = env["NO_PROXY"] = "127.0.0.1,localhost"
        airflow_home = self.work / "airflow-home"
        env.update({
            "HOME": str(self.work / "home"),
            # `airflow standalone` starts its parts as plain `airflow`.
            "PATH": f"{Path(self.airflow).parent}{os.pathsep}{env.get('PATH', os.defpath)}",
            "AIRFLOW_HOME": str(airflow_home),
            "AIRFLOW__CORE__DAGS_FOLDER": str(self.work / "dags"),
            "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
            "AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION": "False",
            "AIRFLOW__CORE__EXECUTOR": "LocalExecutor",
            "AIRFLOW__CORE__PARALLELISM": "8",
            "AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_ALL_ADMINS": "True",
            "AIRFLOW__CORE__EXECUTION_API_SERVER_URL": f"{self.api}/execution/",
            "AIRFLOW__API__HOST": "127.0.0.1",
            "AIRFLOW__API__PORT": str(self.port),
            "AIRFLOW__API__BASE_URL": self.api,
            "AIRFLOW__API__SECRET_KEY": secrets.token_hex(32),
            "AIRFLOW__API_AUTH__JWT_SECRET": secrets.token_hex(32),
            "AIRFLOW__USAGE_DATA_COLLECTION__ENABLED": "False",
            "AIRFLOW__OPENLINEAGE__NAMESPACE": "nova-live-check",
            "AIRFLOW__OPENLINEAGE__TRANSPORT": json.dumps({
                "type": "file", "append": True,
                "log_file_path": str(self.work / "openlineage.ndjson"),
            }),
            "NOVAFABRIC_HOME": str(self.work / "nova-home"),
            "NOVA_LIVE_ROOT": str(self.root),
            "NOVA_LIVE_VOLATILE": str(self.root / "volatile"),
            "NOVA_LIVE_NOVA": self.nova,
            "NOVA_LIVE_PYTHON": self.nova_python,
            "NOVA_LIVE_API": self.api,
            "NOVA_LIVE_CA": self.ca,
            "NOVA_LIVE_AGENT": str(self.work / "dags" / "agent.py"),
            "NOVA_DEMO_NOVA": self.nova,
            "NOVA_DEMO_CAPSULE_ROOT": str(self.root / "demo-capsules"),
            "DEMO_FAKE_TOKEN": FAKE_TOKEN,
            "AIRFLOW_CONN_NOVA_LIVE": f"postgres://demo:{CONNECTION_PASSWORD}@127.0.0.1:9/x",
            "MLFLOW_DISABLE_TELEMETRY": "true",
            "MLFLOW_DISABLE_AGENT_HINT": "1",
        })
        return env

    # -- set-up ----------------------------------------------------------------

    def install(self, nova_wheel: str | None) -> None:
        for name in ENVIRONMENTS:
            _run([sys.executable, "-m", "venv", str(self.work / name)])
        pip = [self.nova_python, "-m", "pip", "install", "--quiet"]
        if nova_wheel is None:
            _run([self.nova_python, "-m", "pip", "wheel", "--quiet", "--no-deps",
                  "--wheel-dir", str(self.work / "dist"), str(REPO)])
            (built,) = (self.work / "dist").glob("novafabric-*.whl")
            nova_wheel = str(built)
        _run([*pip, nova_wheel])
        # NovaFabric with MLflow, as on the host that publishes; Airflow's stays without both.
        _run([self.mlflow_python, *pip[1:], f"{nova_wheel}[otlp]", f"mlflow=={MLFLOW_VERSION}"])
        pip[0] = self.airflow_python
        _run([*pip, f"apache-airflow=={AIRFLOW_VERSION}",
              "apache-airflow-providers-openlineage", "--constraint", CONSTRAINTS])
        # A copy: building in the checkout would leave files there.
        source = self.work / "provider-source"
        shutil.copytree(REPO / "integrations" / "airflow", source)
        _run([*pip, str(source), "--constraint", CONSTRAINTS])

    def prepare(self) -> None:
        for path in ("home", "nova-home", "airflow-home", "dags", "mlflow", "evidence/capsules",
                     "evidence/receipts", "evidence/demo-capsules"):
            (self.work / path).mkdir(parents=True)
        for source in (REPO / "examples" / "airflow-dag").glob("*.py"):
            shutil.copy(source, self.work / "dags")
        shutil.copy(Path(__file__).with_name("nova_live_dags.py"), self.work / "dags")
        if MEMORY_DISK.is_dir():
            self.volatile = Path(tempfile.mkdtemp(prefix="nova-airflow-live-", dir=MEMORY_DISK))
            self.env["NOVA_LIVE_VOLATILE"] = str(self.volatile)
        else:  # not Linux: the `memory` case then fails, and says so
            (self.root / "volatile").mkdir()
        # The library code below starts nova too; it must not use the caller's settings.
        os.environ.update(self.env)
        _run([self.nova, "seal", "init"], env=self.env)

    def start(self, wanted: tuple[str, ...] = DAGS) -> None:
        """Start Airflow and wait until it has parsed the DAGs in *wanted*."""
        log_file = self.work / "standalone.log"
        log = log_file.open("wb")
        self.server = subprocess.Popen(
            [self.airflow, "standalone"], env=self.env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )

        def ready() -> bool:
            assert self.server is not None
            if self.server.poll() is not None:
                raise RuntimeError(f"airflow standalone exited {self.server.returncode}")
            # Each part runs in a thread. If one cannot start, standalone itself goes on.
            if b"Exception in thread" in log_file.read_bytes():
                raise RuntimeError("a part of airflow standalone did not start")
            try:
                self.token = self.token or self.call("GET", "/auth/token")["access_token"]
                return all(self.call("GET", f"/api/v2/dags/{dag}") for dag in wanted)
            except OSError:  # not listening yet, or a DAG that is not parsed yet
                return False

        try:
            _until(ready, START_TIMEOUT_S, "Airflow and its DAGs")
        except Exception as exc:
            time.sleep(1)  # for the rest of a traceback
            lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            print("\n".join(["--- end of standalone.log", *lines[-40:], "---"]), flush=True)
            if self.token and isinstance(exc, TimeoutError):
                print(json.dumps(self.call("GET", "/api/v2/importErrors"), indent=1))
            raise

    def start_mlflow(self) -> None:
        folder = self.work / "mlflow"
        with (folder / "server.log").open("wb") as log:
            self.mlflow = subprocess.Popen(
                [self.mlflow_python, "-m", "mlflow", "server", "--backend-store-uri",
                 f"sqlite:///{folder / 'mlflow.db'}", "--artifacts-destination",
                 str(folder / "artifacts"), "--host", "127.0.0.1", "--port",
                 str(self.mlflow_port), "--workers", "1"],
                env=self.env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True)

        def ready() -> bool:
            assert self.mlflow is not None
            if self.mlflow.poll() is not None:
                raise RuntimeError(f"mlflow server exited {self.mlflow.returncode}")
            try:
                self.experiment = self.tracking(
                    "experiments/create", {"name": "nova-live"})["experiment_id"]
            except OSError:  # not listening yet
                return False
            return True

        _until(ready, START_TIMEOUT_S, "the MLflow server")

    def stop(self) -> None:
        try:
            self._stop_servers()
        finally:
            if self.volatile is not None:
                shutil.rmtree(self.volatile, ignore_errors=True)

    def _stop_servers(self) -> None:
        if self.mlflow is not None and self.mlflow.poll() is None:
            os.killpg(self.mlflow.pid, signal.SIGKILL)
            self.mlflow.wait(timeout=30)
        if self.server is None or self.server.poll() is not None:
            return
        self.server.send_signal(signal.SIGINT)
        try:
            self.server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(self.server.pid, signal.SIGKILL)

    # -- Airflow's REST API ----------------------------------------------------

    def call(
        self, method: str, path: str, body: object = None, url: str | None = None
    ) -> Any:
        request = urllib.request.Request((url or self.api) + path, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token and url is None:
            request.add_header("Authorization", f"Bearer {self.token}")
        data = None if body is None else json.dumps(body).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, data, timeout=30) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                print(f"{method} {path}: {error.code} {error.read()[:300]!r}")
            raise

    def trigger(self, name: str, dag_id: str, run_id: str, conf: dict[str, str]) -> None:
        self.call("POST", f"/api/v2/dags/{dag_id}/dagRuns",
                  {"dag_run_id": run_id, "logical_date": None, "conf": conf})
        self.runs[name] = f"/api/v2/dags/{dag_id}/dagRuns/{urllib.parse.quote(run_id)}"

    def pages(self, name: str) -> list[Any]:
        base = f"{self.runs[name]}/taskInstances?limit=3&offset="
        pages = [self.call("GET", f"{base}0")]
        while (offset := 3 * len(pages)) < pages[0]["total_entries"]:
            pages.append(self.call("GET", f"{base}{offset}"))
        return pages

    def states(self, name: str) -> dict[tuple[str, int], tuple[str | None, int]]:
        """``(task, map index)`` to ``(state, try number)``."""
        return {(i["task_id"], i["map_index"]): (i["state"], i["try_number"])
                for page in self.pages(name) for i in page["task_instances"]}

    def expect_states(self, name: str, wanted: dict[str, str]) -> None:
        states = self.states(name)
        actual = {task: states.get((task, -1), ("absent", 0))[0] for task in wanted}
        expect(actual, wanted, f"task states of {name}")

    def reference(
        self, task_id: str, name: str = "operators", key: str = "nova_evidence"
    ) -> dict[str, Any]:
        value = self.call(
            "GET", f"{self.runs[name]}/taskInstances/{task_id}/xcomEntries/{key}")["value"]
        decoded = json.loads(value) if isinstance(value, str) else value
        assert isinstance(decoded, dict)
        return decoded

    # -- MLflow ----------------------------------------------------------------

    def tracking(self, path: str, body: object) -> Any:
        return self.call("POST", f"/api/2.0/mlflow/{path}", body, self.mlflow_url)

    def own_run(self) -> str:
        """An MLflow run that a user made without NovaFabric."""
        made = self.tracking("runs/create", {"experiment_id": self.experiment, "start_time": 1})
        return str(made["run"]["info"]["run_id"])

    def carriers(self, capsule_run_id: str) -> list[str]:
        """The active MLflow runs that carry this capsule's run id, from MLflow itself."""
        found = self.tracking("runs/search", {
            "experiment_ids": [self.experiment], "max_results": 100,
            "filter": f"tags.`novafabric.capsule.run_id` = '{capsule_run_id}'"})
        return [run["info"]["run_id"] for run in found.get("runs", [])]

    def nova_side(self, requests: list[tuple[str, list[str], dict[str, Any]]]) -> list[Any]:
        """The receipts of NovaFabric's own functions, run beside MLflow."""
        done = subprocess.run(
            [self.mlflow_python, str(NOVA_SIDE)], env=self.env, capture_output=True, text=True,
            input="".join(json.dumps(request) + "\n" for request in requests),
            check=False, timeout=300)
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        if len(answers) != len(requests) or not all("value" in a for a in answers):
            raise RuntimeError(f"nova_side: {answers}\n{done.stderr[-2000:]}")
        return [answer["value"] for answer in answers]

    def joined(self, name: str) -> dict[tuple[str, int, int], mlflow_join.Row]:
        """The join of one DAG run with every MLflow receipt and the scheduler's task list."""
        dag_id, run_id = self.ids(name)
        states = completeness.task_states(self.pages(name), dag_id=dag_id, dag_run_id=run_id)
        report = mlflow_join.join_run(
            str(self.root / "receipts"), str(self.root / "capsules"), self.mlflow_receipts,
            dag_id=dag_id, dag_run_id=run_id, states=states)
        expect((report.missing_tries_checked, report.rejected_airflow, report.rejected_mlflow),
               (True, 0, 0), "task list and rejected receipts")
        return {(t.task_id, t.map_index, t.row.try_number): t.row for t in report.rows}

    # -- evidence --------------------------------------------------------------

    def ids(self, name: str) -> tuple[str, str]:
        """The DAG id and the DAG run id."""
        dag_id, _, run_id = self.runs[name].removeprefix("/api/v2/dags/").partition("/dagRuns/")
        return dag_id, urllib.parse.unquote(run_id)

    def tries(
        self, name: str, task_id: str, map_index: int = -1, deployment: str | None = None
    ) -> receipts.Loaded:
        dag_id, run_id = self.ids(name)
        return receipts.load(
            str(self.root / "receipts"), dag_id=dag_id, dag_run_id=run_id,
            task_id=task_id, map_index=map_index, deployment=deployment)

    def capsule_of(self, name: str, task_id: str) -> Path:
        (receipt,) = self.tries(name, task_id).receipts
        return self.root / "capsules" / receipt.capsule_path

    def nova_ok(self, *arguments: str) -> bool:
        return subprocess.run(
            [self.nova, *arguments], env=self.env, capture_output=True, check=False, timeout=120,
        ).returncode == 0


def installed_versions(python: str, names: tuple[str, ...]) -> dict[str, str | None]:
    """The version of each distribution in the environment of *python*; None if absent."""
    code = (
        "import importlib.metadata as m, json, sys\n"
        "found = {}\n"
        "for name in sys.argv[1:]:\n"
        "    try:\n"
        "        found[name] = m.version(name)\n"
        "    except m.PackageNotFoundError:\n"
        "        found[name] = None\n"
        "print(json.dumps(found))"
    )
    found: dict[str, str | None] = json.loads(_run([python, "-I", "-c", code, *names]))
    return found


def _free_ports() -> tuple[int, int]:
    with socket.socket() as first, socket.socket() as second:
        first.bind(("127.0.0.1", 0))
        second.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def _run(argv: list[str], env: dict[str, str] | None = None) -> str:
    done = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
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


def _is_running(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text(encoding="utf-8")), 0)
    except ProcessLookupError:
        return False
    return True


# -- checks: installation ------------------------------------------------------


@check("installed-versions", "each component of the version matrix is listed in versions.json")
def _(live: Live) -> None:
    record = {
        "python": "{}.{}.{}".format(*sys.version_info[:3]),
        "environments": {
            name: installed_versions(str(live.work / name / "bin" / "python"), wanted)
            for name, wanted in VERSIONS.items()
        },
    }
    (live.work / "versions.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    print(f"      {json.dumps(record)}", flush=True)
    absent = [n for found in record["environments"].values() for n, v in found.items() if not v]
    expect(absent, [], "components without a version")


@check("core-without-airflow", "the NovaFabric wheel neither installs nor imports Airflow")
def _(live: Live) -> None:
    out = _run([live.nova_python, "-c",
                "import importlib.metadata as m, sys, novafabric.cli.main;"
                "print([d.name for d in m.distributions() if 'airflow' in d.name.lower()],"
                " [n for n in sys.modules if n.split('.')[0] == 'airflow'])"], env=live.env)
    expect(out.split("\n")[0], "[] []", "Airflow in NovaFabric's environment")


@check("provider-install", "the provider installs, imports and is found by Airflow")
def _(live: Live) -> None:
    _run([live.airflow_python, "-m", "pip", "check"], env=live.env)
    _run([live.airflow_python, "-c",
          "from novafabric_airflow import NovaCaptureOperator, NovaVerifyOperator"], env=live.env)
    listed = _run([live.airflow, "providers", "list", "--output", "json"], env=live.env)
    if "novafabric-airflow" not in listed:
        raise AssertionError("`airflow providers list` does not name novafabric-airflow")


@check("dag-parse", "the installed Airflow parses every DAG file without an import error")
def _(live: Live) -> None:
    errors = live.call("GET", "/api/v2/importErrors")
    expect((errors["total_entries"], errors["import_errors"]), (0, []), "import errors")


# -- checks: the example DAG ---------------------------------------------------


@check("example-dag", "examples/airflow-dag: a success and a failure, each with a valid capsule")
def _(live: Live) -> None:
    live.expect_states("example", {
        "capture_success": "success", "validate_success": "success", "deliver_success": "success",
        "capture_failure": "failed", "validate_failure": "success",
        "deliver_failure": "upstream_failed",
    })
    capsules = [p.parent for p in (live.root / "demo-capsules").rglob("capsule.yaml")]
    expect(len(capsules), 2, "capsules of the example DAG")


# -- checks: operators ---------------------------------------------------------


@check("capture-and-verify", "a capsule is sealed, archived and accepted, with a pinned signer")
def _(live: Live) -> None:
    live.expect_states("operators", {"ok": "success", "check_ok": "success"})
    reference = live.reference("ok")
    expect((reference["exit_code"], reference["evidence"], reference["archive"]),
           (0, "CAPTURED", "ARCHIVED"), "reference in XCom")


@check("exit-code", "a failed command fails its task, keeps its exit code and leaves a capsule")
def _(live: Live) -> None:
    live.expect_states("operators", {
        "failing": "failed", "check_failing": "success", "deliver_failing": "upstream_failed"})
    reference = live.reference("failing")
    expect((reference["exit_code"], reference["archive"]), (3, "ARCHIVED"), "reference in XCom")


@check("retries", "each try keeps its own capsule")
def _(live: Live) -> None:
    found = live.tries("operators", "failing")
    expect([r.try_number for r in found.receipts], [1, 2], "tries with a receipt")
    expect(len({r.capsule_run_id for r in found.receipts}), 2, "different capsules")


@check("mapped-tasks", "each map index keeps its own capsule and is checked against it")
def _(live: Live) -> None:
    states = live.states("operators")
    for index in (0, 1):
        for task_id in ("mapped", "check_mapped"):
            expect(states.get((task_id, index)), ("success", 1), f"{task_id}[{index}]")
        expect(len(live.tries("operators", "mapped", index).receipts), 1, f"receipts of {index}")


@check("templated-argument", "a templated value is one argument and is never run by a shell")
def _(live: Live) -> None:
    capsule = live.capsule_of("operators", "ok")
    text = (capsule / "outputs" / "stdout.txt").read_text(encoding="utf-8")
    if f"note: {live_note(live)}" not in text:
        raise AssertionError("the note did not reach the agent as it was typed")
    if (live.root / "shell-ran").exists():
        raise AssertionError("a shell ran the argument")


@check("fail-open", "without nova the command still runs, and only the check blocks")
def _(live: Live) -> None:
    live.expect_states("operators", {
        "uncaptured": "success", "check_uncaptured": "failed",
        "deliver_uncaptured": "upstream_failed", "unrelated": "success"})


@check("fake-token", "a token printed by the agent is in no capsule, receipt or task log")
def _(live: Live) -> None:
    folders = (live.root, live.work / "airflow-home" / "logs")
    files = [p for folder in folders for p in folder.rglob("*") if p.is_file()]
    printed = [p for p in files if p.name == "stdout.txt" and b"debug: token=" in p.read_bytes()]
    if not printed:
        raise AssertionError("no agent printed the token, so this checks nothing")
    leaks = [str(p) for p in files if FAKE_TOKEN.encode() in p.read_bytes()]
    expect(leaks, [], "files with the token")


@check("hostile-values", "conf, params and a run id with shell text or a dash stay one argument")
def _(live: Live) -> None:
    marker = live.root / "hostile-ran"
    text = (f"--output-dir=/nowhere; touch {marker} $(touch {marker}) `touch {marker}`"
            f"\ntouch {marker}\n{{{{ 7 * 7 }}}} '\"")
    live.trigger("security", "nova_live_security", "--help",
                 {"text": text, "option": "--", "token": CONF_TOKEN})
    _until(lambda: live.call("GET", live.runs["security"])["state"] in ("success", "failed"),
           RUN_TIMEOUT_S, "the end of the security run")
    live.expect_states("security", {"hostile": "success"})
    received = json.loads((live.root / "hostile.json").read_text(encoding="utf-8"))
    expect(received, [text, text, "--help", "--"], "arguments of the command")
    expect(marker.exists(), False, "a shell ran one of the values")
    expect(live.nova_ok("validate", str(live.capsule_of("security", "hostile"))), True,
           "nova validate")


@check("token-routes", "tokens from conf and a connection reach the command and no evidence")
def _(live: Live) -> None:
    live.expect_states("security", {"tokens": "success"})
    received = json.loads((live.root / "tokens.json").read_text(encoding="utf-8"))
    expect((len(received), received[0], received[2]),
           (4, *(hashlib.sha256(t.encode()).hexdigest()
                 for t in (CONF_TOKEN, CONNECTION_PASSWORD))), "what the command got")
    capsule = live.capsule_of("security", "tokens")
    if "[REDACTED" not in (capsule / "outputs" / "stdout.txt").read_text(encoding="utf-8"):
        raise AssertionError("the command printed no token, so this checks nothing")
    dag_id, run_id = live.ids("security")
    (row,) = lineage.correlate(
        str(live.root / "receipts"), str(live.root / "capsules"), dag_id=dag_id,
        dag_run_id=run_id, task_id="tokens", map_index=-1, nova=live.nova).rows
    expect(row.state, lineage.MATCHED, "lineage")
    texts = {"events": json.dumps(row.events),
             "xcom": json.dumps(live.reference("tokens", "security"))}
    for folder in (live.root, live.work / "airflow-home" / "logs"):
        texts |= {str(p): p.read_bytes().decode("utf-8", "replace")
                  for p in folder.rglob("*") if p.is_file()}
    leaks = sorted(where for where, text in texts.items()
                   if CONF_TOKEN in text or CONNECTION_PASSWORD in text)
    expect(leaks, [], "places with a token")


# -- checks: interruption ------------------------------------------------------


def _interrupted(live: Live, task_id: str) -> None:
    pid_file = live.root / f"{task_id}.pid"
    _until(lambda: not _is_running(pid_file), 90, f"end of the agent of {task_id}")
    _until(lambda: bool(live.tries("interrupt", task_id).receipts), 60, "its receipt")
    live.expect_states("interrupt", {task_id: "failed"})
    capsule = live.capsule_of("interrupt", task_id)
    if "aborted" not in (capsule / "capsule.yaml").read_text(encoding="utf-8"):
        raise AssertionError("the capsule does not say aborted")
    expect(live.nova_ok("validate", str(capsule)), True, "nova validate")


@check("timeout", "a task over its execution_timeout ends the agent and leaves a valid capsule")
def _(live: Live) -> None:
    _interrupted(live, "timeout")


@check("killed", "a task marked failed while it runs ends the agent and leaves a valid capsule")
def _(live: Live) -> None:
    _interrupted(live, "killed")


# -- checks: what may be called archived ---------------------------------------


@check("archive-states", "only a declared, persisted and unchanged capsule is ARCHIVED")
def _(live: Live) -> None:
    states = live.states("archive")
    for case, at_capture in (("undeclared", "UNKNOWN"), ("memory", "UNKNOWN"),
                             ("unlisted", "UNKNOWN"), ("changed", "ARCHIVED")):
        # The workload's result and the evidence check stay apart from the archive state.
        expect({task: states.get((task, -1), ("absent", 0))[0]
                for task in (case, f"check_{case}", f"require_{case}")},
               {case: "success", f"check_{case}": "success", f"require_{case}": "failed"},
               f"task states of {case}")
        reference = live.reference(case, "archive")
        expect((reference["exit_code"], reference["evidence"], reference["archive"]),
               (0, "CAPTURED", at_capture), f"reference of {case}")
        answer = live.reference(f"check_{case}", "archive", key="return_value")
        expect((answer["state"], answer["archive"]), ("VALID", "UNKNOWN"), f"check of {case}")
    log = "".join(p.read_text(encoding="utf-8", errors="replace")
                  for p in (live.work / "airflow-home" / "logs").rglob("*.log")
                  if "task_id=require_" in str(p))
    expect("evidence gate: archive UNKNOWN" in log, True, "why the requiring task failed")


# -- checks: completeness gate -------------------------------------------------


def _gate(live: Live, name: str, verdict: str, reasons: set[str]) -> None:
    passed = verdict == completeness.PASS
    live.expect_states(name, {
        "gate": "success" if passed else "failed",
        "publish": "success" if passed else "upstream_failed", "unrelated": "success"})
    run_id = live.runs[name].rpartition("/")[2]
    report = json.loads((live.root / f"gate-{run_id}.json").read_text(encoding="utf-8"))
    expect((report["verdict"], {f["reason"] for f in report["findings"]}),
           (verdict, reasons), "gate report")


@check("gate-pass", "a complete run passes the gate on the scheduler's own task list")
def _(live: Live) -> None:
    _gate(live, "gate-complete", completeness.PASS, set())


@check("gate-withheld", "a withheld receipt stops only the step behind the gate")
def _(live: Live) -> None:
    _gate(live, "gate-withheld", completeness.FAIL, {"missing_capsule"})


@check("gate-changed", "a changed capsule stops only the step behind the gate")
def _(live: Live) -> None:
    _gate(live, "gate-changed", completeness.FAIL, {"capsule_changed"})


@check("bad-signature", "a sealed capsule that was edited is refused by the real nova verify")
def _(live: Live) -> None:
    capsule = live.capsule_of("operators", "ok")
    expect(live.nova_ok("verify", "--ca-bundle", live.ca, str(capsule)), True, "before the edit")
    copy = live.work / "edited" / capsule.name
    shutil.copytree(capsule, copy)
    os.chmod(copy / "outputs" / "stdout.txt", 0o600)
    with (copy / "outputs" / "stdout.txt").open("a", encoding="utf-8") as stream:
        stream.write("added\n")
    expect(live.nova_ok("verify", "--ca-bundle", live.ca, str(copy)), False, "after the edit")


@check("deployment", "a receipt matches its own deployment, and none or another one never")
def _(live: Live) -> None:
    found = {name: live.tries("gate-complete", "plan", deployment=name)
             for name in ("live-a", "live-b", None)}
    expect({name: (len(f.receipts), len(f.unknown_deployment)) for name, f in found.items()},
           {"live-a": (1, 0), "live-b": (0, 0), None: (0, 1)}, "matching and unknown receipts")


# -- checks: OpenLineage -------------------------------------------------------


def _correlated(
    live: Live, parent: lineage.ParentRun | None = None
) -> tuple[lineage.Row, ...]:
    return lineage.correlate(
        str(live.root / "receipts"), str(live.root / "capsules"), dag_id="nova_live_operators",
        dag_run_id=SECRET_RUN_ID, task_id="failing", map_index=-1, expected_tries=[1, 2, 3],
        parent=parent, nova=live.nova).rows


@check("lineage-tries", "real tries join their capsules; a try that never ran is UNKNOWN")
def _(live: Live) -> None:
    expect([(r.try_number, r.state) for r in _correlated(live)],
           [(1, lineage.MATCHED), (2, lineage.MATCHED), (3, lineage.UNKNOWN)], "rows")


@check("lineage-secret", "a secret-like run id is redacted in the events")
def _(live: Live) -> None:
    events = [e for row in _correlated(live) for e in row.events]
    ids = {e["run"]["facets"][lineage.FACET_KEY]["dagRunId"] for e in events}
    expect(ids, {"[REDACTED]"}, "dagRunId")
    expect(SECRET_RUN_ID in json.dumps(events), False, "run id in the events")


@check("lineage-no-double", "Airflow's OpenLineage provider reports none of the capsules' runs")
def _(live: Live) -> None:
    lines = (live.work / "openlineage.ndjson").read_text(encoding="utf-8").splitlines()
    theirs = {json.loads(line)["run"]["runId"] for line in lines if line.strip()}
    if not theirs:
        raise AssertionError("the provider wrote no event, so this checks nothing")
    ours = {row.openlineage_run_id for row in _correlated(live)} - {None}
    expect((len(ours), ours & theirs), (2, set()), "runs of the capsules, and shared ones")


@check("lineage-parent", "the events name the Airflow run that its provider reported")
def _(live: Live) -> None:
    lines = (live.work / "openlineage.ndjson").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines if line.strip()]
    (run_id, namespace), = {(e["run"]["runId"], e["job"]["namespace"]) for e in events
                            if e["job"]["name"] == "nova_live_operators"}
    parent = lineage.ParentRun(run_id, namespace, "nova_live_operators")
    rows = [row for row in _correlated(live, parent) if row.state == lineage.MATCHED]
    expect([row.parent_linked for row in rows], [True, True], "linked tries")
    named = {e["run"]["facets"]["parent"]["run"]["runId"] for r in rows for e in r.events}
    expect(named, {run_id}, "parent run")


# -- checks: the join to MLflow --------------------------------------------------


def _expect_joined(live: Live, name: str, tries: list[tuple[str, int, int]]) -> list[str]:
    """Each try is joined to the one run that MLflow itself shows; return those runs."""
    rows = live.joined(name)
    named = []
    for key in tries:
        row = rows[key]
        expect((row.state, row.reason), (mlflow_join.JOINED, None), f"{key} of {name}")
        (mine,) = [r for r in live.tries(name, key[0], key[1]).receipts if r.try_number == key[2]]
        expect((row.capsule_run_id, row.capsule_digest),
               (mine.capsule_run_id, mine.capsule_digest), f"capsule of {key}")
        expect(live.carriers(mine.capsule_run_id), [row.mlflow_run_id], f"MLflow run of {key}")
        named.append(str(row.mlflow_run_id))
    return named


@check("join-tries", "each try and map index joins its own capsule and MLflow run")
def _(live: Live) -> None:
    named = _expect_joined(live, "operators",
                           [("failing", -1, 1), ("failing", -1, 2), ("mapped", 0, 1)])
    expect(len(set(named)), 3, "different MLflow runs")


@check("join-backfill", "a backfill and a run by hand of one task are never merged")
def _(live: Live) -> None:
    named = [run for name in ("daily", "backfill-0", "backfill-1")
             for run in _expect_joined(live, name, [("daily", -1, 1)])]
    expect(len(set(named)), 3, "different MLflow runs")


@check("join-other-dag", "failed tasks of another DAG join there and nowhere else")
def _(live: Live) -> None:
    named = _expect_joined(live, "interrupt", [("timeout", -1, 1), ("killed", -1, 1)])
    theirs = {row.mlflow_run_id for row in live.joined("operators").values()} - {None}
    expect((len(set(named)), set(named) & theirs), (2, set()), "runs of the DAG, and shared ones")


@check("join-missing", "a missing side is UNKNOWN with its reason, and no task is guessed")
def _(live: Live) -> None:
    rows = live.joined("operators")
    expect({key: (rows[key].state, rows[key].reason)
            for key in (("ok", -1, 1), ("uncaptured", -1, 1), ("unrelated", -1, 1))},
           {("ok", -1, 1): (mlflow_join.UNKNOWN, "no_mlflow_receipt"),
            ("uncaptured", -1, 1): (mlflow_join.UNKNOWN, "no_airflow_receipt"),
            ("unrelated", -1, 1): (mlflow_join.UNKNOWN, "no_airflow_receipt")}, "rows")
    expect(sorted(key for key, row in rows.items() if row.state == mlflow_join.JOINED),
           [("failing", -1, 1), ("failing", -1, 2), ("mapped", 0, 1)], "joined tries")


@check("join-two-candidates", "with two MLflow runs for one capsule none is picked")
def _(live: Live) -> None:
    (mine,) = live.tries("operators", "mapped", 1).receipts
    expect(len(live.carriers(mine.capsule_run_id)), 2, "runs that MLflow itself shows")
    row = live.joined("operators")["mapped", 1, 1]
    expect((row.state, row.reason, row.mlflow_run_id),
           (mlflow_join.CONFLICT, "several_mlflow_runs", None), "row")


# ------------------------------------------------------------------------------


def live_note(live: Live) -> str:
    return f"$(touch {live.root}/shell-ran); touch {live.root}/shell-ran"


def drive(live: Live) -> None:
    """Start every DAG run, kill one task, and wait for all of them to end."""
    live.trigger("operators", "nova_live_operators", SECRET_RUN_ID, {"note": live_note(live)})
    live.trigger("interrupt", "nova_live_interrupt", "interrupt", {})
    live.trigger("example", "novafabric_synthetic_agent", "example", {})
    for name, damage in (("complete", ""), ("withheld", "withhold"), ("changed", "edit")):
        live.trigger(f"gate-{name}", "nova_live_gate", name, {"damage": damage})
    live.trigger("archive", "nova_live_archive", "archive", {})
    live.trigger("daily", "nova_live_daily", "by-hand", {})
    post_while_busy(live, "/api/v2/backfills", {
        "dag_id": "nova_live_daily", "from_date": "2026-01-02T00:00:00Z",
        "to_date": "2026-01-03T00:00:00Z"})
    _until((live.root / "killed.pid").exists, RUN_TIMEOUT_S, "the agent to kill")
    live.call("PATCH", f"{live.runs['interrupt']}/taskInstances/killed", {"new_state": "failed"})

    def backfilled() -> bool:
        runs = live.call("GET", "/api/v2/dags/nova_live_daily/dagRuns?limit=100")["dag_runs"]
        ids = sorted(r["dag_run_id"] for r in runs if r["run_type"] == "backfill")
        for number, run_id in enumerate(ids):
            live.runs[f"backfill-{number}"] = (
                f"/api/v2/dags/nova_live_daily/dagRuns/{urllib.parse.quote(run_id)}")
        return len(ids) == 2

    _until(backfilled, RUN_TIMEOUT_S, "the two runs of the backfill")

    def ended() -> bool:
        return all(live.call("GET", path)["state"] in ("success", "failed")
                   for path in live.runs.values())

    _until(ended, RUN_TIMEOUT_S, "the end of every DAG run")


def post_while_busy(live: Live, path: str, body: object) -> None:
    """POST, and again while Airflow answers 503: its SQLite database was locked."""

    def done() -> bool:
        try:
            live.call("POST", path, body)
        except urllib.error.HTTPError as error:
            if error.code != 503:
                raise
            return False
        return True

    _until(done, RUN_TIMEOUT_S, f"POST {path}")


def publish(live: Live) -> None:
    """Give MLflow the ids of the capsules, and keep the receipts of that.

    ``ok`` is left out, and two runs of the user's own are linked to ``mapped[1]``.
    """
    live.start_mlflow()
    where = {"tracking_uri": live.mlflow_url, "dry_run": False}
    into = {**where, "experiment_id": live.experiment}

    def capsules(name: str, task_id: str, map_index: int = -1) -> list[str]:
        _until(lambda: bool(live.tries(name, task_id, map_index).receipts), 60,
               f"a receipt of {task_id}")
        return [str(live.root / "capsules" / r.capsule_path)
                for r in live.tries(name, task_id, map_index).receipts]

    first, *later = capsules("operators", "failing")
    for name, task_id in (("daily", "daily"), ("backfill-0", "daily"), ("backfill-1", "daily"),
                          ("interrupt", "timeout"), ("interrupt", "killed")):
        later += capsules(name, task_id)
    later += capsules("operators", "mapped", 0)
    (twice,) = capsules("operators", "mapped", 1)
    receipts_of = live.nova_side([
        ("link", [first, live.own_run()], where),
        *(("publish", [capsule], into) for capsule in later),
        ("publish", [later[0]], into),  # again: the run is found, not created
        ("link", [twice, live.own_run()], where),
        ("link", [twice, live.own_run()], where),
        ("publish", [twice], into),
    ])
    expect([r["status"] for r in receipts_of],
           [*["published"] * (len(later) + 1), "already_published", "published", "published",
            "already_published"], "statuses")
    # Without the two link receipts, which name two runs, only the count tells.
    live.mlflow_receipts = [*receipts_of[:-3], receipts_of[-1]]
    (live.work / "mlflow" / "receipts.json").write_text(
        json.dumps(receipts_of, indent=1), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-airflow-live",
                        help="folder for everything this writes; on a disk, not tmpfs")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    parser.add_argument("--reuse", action="store_true",
                        help="use the environments an earlier run left in --work")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    work = args.work.resolve()
    if args.reuse:
        if not all((work / name).is_dir() for name in ENVIRONMENTS):
            parser.error(f"{work} holds no environments to reuse")
        for path in work.iterdir():  # only what an earlier run of this script wrote
            if path.name in ("home", "nova-home", "airflow-home", "dags", "evidence", "edited",
                             "mlflow"):
                shutil.rmtree(path)
            elif path.name in ("openlineage.ndjson", "standalone.log"):
                path.unlink()
    elif work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work, or pass --reuse")
    work.mkdir(parents=True, exist_ok=True)

    live = Live(work)
    began = time.monotonic()
    failed = 0
    try:
        steps: list[tuple[str, Callable[[], None]]] = [
            ("prepare", live.prepare), ("start", live.start),
            ("run the DAGs", lambda: drive(live)), ("publish to MLflow", lambda: publish(live)),
        ]
        if not args.reuse:
            steps.insert(0, ("install", lambda: live.install(args.nova_wheel)))
        for step, action in steps:
            print(f"... {step} ({time.monotonic() - began:.0f} s)", flush=True)
            try:
                action()
            except Exception:
                failed += 1
                print(f"FAIL  set-up: {step}\n{traceback.format_exc()}", flush=True)
                if step not in ("run the DAGs", "publish to MLflow"):
                    print(f"FAIL: set-up failed, no check was run; everything is in {work}")
                    return 1
                # Some runs may have ended: each check says what it could not find.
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
