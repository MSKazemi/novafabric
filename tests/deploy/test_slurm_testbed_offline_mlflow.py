"""The offline-then-publish proof of the Slurm test bed, rehearsed without Slurm or MLflow.

The job script and ``offline_mlflow_check.py`` are the real ones, and so are the capsules,
their seals and ``publish_run``. Slurm's variables and the MLflow server and client are
stand-ins, so this shows that the script checks what it says, not that the test bed works.
"""

from __future__ import annotations

import re
import socket
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

import novafabric

BED = Path(__file__).resolve().parents[2] / "deploy" / "hpc" / "slurm-testbed"
CHECK = BED / "offline_mlflow_check.py"
SRC = str(Path(novafabric.__file__).parents[1])
ROUTES = "Iface\tDestination\tGateway\neth0\t000012AC\t00000000\n"

# The server keeps runs in a JSON file; the client sends it one call for each method.
STAND_IN = '''
import json, os, sys, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS


class MlflowClient:
    def __init__(self, tracking_uri):
        self.uri = tracking_uri

    def _call(self, *call):
        with urllib.request.urlopen(self.uri + "/call", json.dumps(call).encode(), 5) as answer:
            return json.loads(answer.read())

    def _run(self, r):
        return NS(info=NS(run_id=r["id"], status=r["status"], lifecycle_stage="active"),
                  data=NS(tags=r["tags"], params={}, metrics={}))

    def create_experiment(self, name):
        return "1"

    def search_runs(self, ids, filter_string="", run_view_type=1, max_results=1000):
        found = [self._run(r) for r in self._call("all")]
        return [r for r in found if not filter_string
                or r.data.tags["novafabric.capsule.run_id"] in filter_string]

    def create_run(self, experiment_id, start_time=None, tags=None, run_name=None):
        return self._run(self._call("create", {**tags, "mlflow.runName": run_name}))

    def get_run(self, run_id):
        return self._run(self._call("get", run_id))

    def set_terminated(self, run_id, status=None):
        self._call("end", run_id, status)


def serve(store, port):
    runs = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, value):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_GET(self):
            self.answer("OK")

        def do_POST(self):
            name, *args = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if name == "create":
                extra = {"leak": "OUTPUT-MUST-STAY-LOCAL"} if os.environ.get("LEAK") else {}
                runs.append({"id": f"{len(runs):032x}", "status": "RUNNING", "tags": args[0]})
                open(store, "a").write(json.dumps([runs[-1], extra]))
            if name == "all":
                return self.answer(runs)
            run = runs[-1] if name == "create" else next(r for r in runs if r["id"] == args[0])
            if name == "end":
                run["status"] = args[1]
            self.answer(run)

    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    option = dict(zip(sys.argv[2::2], sys.argv[3::2]))
    serve(option["--backend-store-uri"].removeprefix("sqlite:///"), int(option["--port"]))
'''


def _script(name: str) -> str:
    """The file that ``offline-mlflow.sh`` writes to the shared volume as *name*."""
    text = (BED / "offline-mlflow.sh").read_text(encoding="utf-8")
    match = re.search(rf"cat > \$P/{re.escape(name)}\" <<'(\w+)'\n(.*?)^\1$", text, re.M | re.S)
    assert match, name
    return match[2]


def _executable(path: Path, text: str) -> None:
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    path.chmod(0o755)


class Bed:
    def __init__(self, root: Path) -> None:
        self.base, self.bin = root / "shared", root / "bin"
        for folder in (self.base / "runs", self.base / "tasks", self.bin, root / "site"):
            folder.mkdir(parents=True)
        package = root / "site" / "mlflow"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "tracking.py").write_text(STAND_IN)
        _executable(self.bin / "hostname", "#!/bin/sh\necho c1\n")
        _executable(
            self.bin / "nova",
            f'#!/bin/sh\nexec "{sys.executable}" -c '
            '"from novafabric.cli.main import app; app()" "$@"\n',
        )
        # The check starts the ``mlflow`` command that stands beside its interpreter.
        _executable(
            self.bin / "mlflow", f'#!/bin/sh\nexec "{sys.executable}" -m mlflow.tracking "$@"\n'
        )
        self.routes = root / "route"
        self.routes.write_text(ROUTES)
        (self.base / "payload.py").write_text(_script("payload.py"))
        job = _script("job.sh")
        for real, here in (("/shared/venv/bin/nova", self.bin / "nova"),
                           ("/proc/net/route", self.routes), ("/usr/bin/python3", sys.executable)):
            assert real in job
            job = job.replace(real, str(here))
        (self.base / "job.sh").write_text(job)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(root),
            "PYTHONPATH": f"{root / 'site'}:{SRC}", "TESTBED_TRACKING_PORT": str(self.port),
        }

    def run(self, *command: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, env={**self.env, **env}, cwd=self.base, capture_output=True, text=True,
            timeout=300, check=False,
        )

    def job(self, task: str) -> subprocess.CompletedProcess[str]:
        return self.run(
            "bash", str(self.base / "job.sh"), str(self.base), SLURM_JOB_ID=str(71 + int(task)),
            SLURM_ARRAY_JOB_ID="71", SLURM_ARRAY_TASK_ID=task,
        )

    def check(self, action: str) -> list[str]:
        # sys.executable is what the check looks beside for ``mlflow``.
        start = (f"import runpy, sys; sys.executable = {str(self.bin / 'python')!r}; "
                 f"sys.argv = ['check', {action!r}, {str(self.base)!r}]; "
                 f"runpy.run_path({str(CHECK)!r}, run_name='__main__')")
        _executable(self.bin / "python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        return [sys.executable, "-c", start]


@contextmanager
def _listening(bed: Bed) -> Iterator[None]:
    for name in ("connections", "stop", "stopped"):
        (bed.base / name).unlink(missing_ok=True)
    listener = subprocess.Popen(bed.check("listen"), env=bed.env)
    try:
        deadline = time.monotonic() + 60
        while not (bed.base / "connections").exists():
            assert time.monotonic() < deadline and listener.poll() is None
            time.sleep(0.05)
        yield
    finally:
        (bed.base / "stop").touch()
        listener.wait(timeout=60)


@pytest.fixture(scope="module")
def captured(tmp_path_factory: pytest.TempPathFactory) -> Bed:
    """Both tasks of the job, captured and sealed while the listener was up."""
    bed = Bed(tmp_path_factory.mktemp("offline-mlflow"))
    sealed = bed.run(str(bed.bin / "nova"), "seal", "init", NOVAFABRIC_HOME=str(bed.base / "seal"))
    assert sealed.returncode == 0, sealed.stderr
    with _listening(bed), ThreadPoolExecutor(2) as pool:
        for done in pool.map(bed.job, ("0", "1")):
            assert done.returncode == 0, done.stdout + done.stderr
    assert (bed.base / "connections").read_text() == ""
    return bed


def test_two_offline_runs_are_verified_published_and_read_back(captured: Bed) -> None:
    with _listening(captured):
        done = captured.run(*captured.check("publish"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("PASS: ") == 7, done.stdout
    assert "FAIL" not in done.stdout


def test_a_job_that_contacts_the_tracking_address_fails_the_proof(captured: Bed) -> None:
    with _listening(captured):
        socket.create_connection(("127.0.0.1", captured.port), timeout=10).close()
        deadline = time.monotonic() + 30
        while not (captured.base / "connections").read_text():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        done = captured.run(*captured.check("publish"))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: connections to the tracking address by the job" in done.stdout


def test_job_output_in_the_tracking_store_fails_the_proof(captured: Bed) -> None:
    with _listening(captured):
        done = captured.run(*captured.check("publish"), LEAK="1")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAIL: files of the MLflow server with job output or paths" in done.stdout


def test_the_job_refuses_a_node_with_a_default_route(tmp_path: Path) -> None:
    bed = Bed(tmp_path)
    bed.routes.write_text(ROUTES + "eth0\t00000000\t010012AC\n")
    done = bed.job("0")
    assert done.returncode == 97
    assert "not offline" in done.stderr
    assert not list((bed.base / "runs").iterdir())


def test_the_image_that_changes_the_route_is_the_pinned_one() -> None:
    script = (BED / "offline-mlflow.sh").read_text(encoding="utf-8")
    pattern = re.search(r"sed -n '([^']+)' \"\$HERE/docker-compose.yml\"", script)
    assert pattern
    found = subprocess.run(
        ["sed", "-n", pattern[1], str(BED / "docker-compose.yml")],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert len(found) == 1
    assert re.fullmatch(r"nats:[\d.]+-alpine@sha256:[0-9a-f]{64}", found[0])
