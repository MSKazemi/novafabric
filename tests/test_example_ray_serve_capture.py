"""Tests for examples/ray-serve-capture (experimental). Loopback only; Ray is optional."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "ray-serve-capture"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"ray_demo_{name}", EXAMPLE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


synthetic = _load("synthetic")
client = _load("client")


class _Handler(BaseHTTPRequestHandler):
    """The synthetic behaviour of server.py on a standard-library server."""

    served = 0

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def do_POST(self) -> None:  # noqa: N802
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).served += 1
        request_id = f"id-{self.served}"
        if payload["model"] == synthetic.MODEL_SLOW:
            time.sleep(synthetic.SLOW_SECONDS)
        try:
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("X-Request-ID", request_id)
                self.end_headers()
                for chunk in synthetic.sse_chunks(payload):
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    time.sleep(synthetic.CHUNK_SECONDS)
                return
            status, body = synthetic.completion(payload)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Request-ID", request_id)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the timeout and cancel scenarios hang up on purpose


@pytest.fixture
def base_url() -> Iterator[str]:
    _Handler.served = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def test_synthetic_answers_are_deterministic_and_model_selects_the_status() -> None:
    body = client.request_body(synthetic.MODEL_OK)
    assert synthetic.completion(body) == synthetic.completion(dict(body))
    assert synthetic.completion(body)[0] == 200
    assert synthetic.completion(client.request_body(synthetic.MODEL_ERROR))[0] == 500
    assert synthetic.completion(client.request_body("other"))[0] == 404
    assert list(synthetic.sse_chunks(body))[-1] == b"data: [DONE]\n\n"


def test_registry_keeps_default_patterns_and_matches_only_the_local_port() -> None:
    registry_module = _load("registry")
    registry = registry_module.demo_registry(8100)
    assert registry.gen_ai_system("http://127.0.0.1:8100/v1/chat/completions") == (
        registry_module.SYSTEM
    )
    assert registry.is_known("http://127.0.0.1:8100/receipts/v1/chat/completions")
    assert registry.is_known("https://api.openai.com/v1/chat/completions")
    for other in (
        "http://127.0.0.1:81000/v1/chat/completions",
        "http://example.invalid/?u=http://127.0.0.1:8100/v1/",
        "http://127.0.0.1:8100/-/healthz",
        "http://127.0.0.1:8100/other/v1/chat/completions",
    ):
        assert not registry.is_known(other), other


def test_client_refuses_a_non_loopback_url() -> None:
    assert client.main(["--base-url", "http://example.invalid/v1"]) == 2


def test_client_reports_a_missing_endpoint() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    server.server_close()
    assert client.main(["--base-url", f"http://127.0.0.1:{port}/v1"]) == 77


def test_percentile_is_nearest_rank() -> None:
    bench = _load("bench")
    samples = [float(n) for n in range(1, 101)]
    assert bench.percentile(samples, 50) == 50.0
    assert bench.percentile(samples, 95) == 95.0
    assert bench.percentile([7.0], 95) == 7.0
    with pytest.raises(ValueError):
        bench.percentile([], 50)


@pytest.mark.parametrize("masked", [False, True], ids=["stored", "content masked"])
def test_capture_records_one_call_per_scenario(
    tmp_path: Path, base_url: str, masked: bool
) -> None:
    port = int(base_url.rsplit(":", 1)[1].split("/")[0])
    registry_file = tmp_path / "registry.yaml"
    _load("registry").write_registry(registry_file, port)
    env = os.environ.copy()
    env.pop("NOVAFABRIC_CAPSULE_DIR", None)
    env.pop("NOVAFABRIC_CAPTURE_WIRE_RESPONSES", None)
    env["NOVAFABRIC_HOME"] = str(tmp_path / "home")
    env["NOVAFABRIC_AUDIT_LOG_PATH"] = str(tmp_path / "audit.log")
    env["NOVAFABRIC_URL_REGISTRY"] = str(registry_file)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(EXAMPLE), env.get("PYTHONPATH")]))
    masker = ["--masker", _load("demo").MASKER] if masked else []
    runs = tmp_path / "runs"
    result = subprocess.run(
        [
            sys.executable, "-m", "novafabric.cli.main", "capture",
            "--output-dir", str(runs), *masker, "--",
            sys.executable, str(EXAMPLE / "client.py"), "--base-url", base_url,
        ],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    (capsule,) = [p.parent for p in runs.glob("*/capsule.yaml")]
    calls = [
        json.loads(line)
        for line in (capsule / "model-calls.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert len(calls) == len(client.SCENARIOS)
    assert sorted(c["status"] for c in calls) == ["error", "error", "success", "success", "success"]
    # What demo.py joins to the receipts: the id each answer carried, none for the timeout.
    assert sorted(_load("demo").response_ids(capsule)) == ["id-1", "id-2", "id-4", "id-5"]
    # The demo asks capture to keep none of what was asked or answered.
    sent_or_answered = (b"synthetic demo question", b"synthetic answer", b"requested failure")
    holding = {
        text for path in capsule.rglob("*") if path.is_file()
        for text in sent_or_answered if text in path.read_bytes()
    }
    assert holding == (set() if masked else set(sent_or_answered))


def test_the_demo_reads_only_finished_receipts(tmp_path: Path) -> None:
    demo = _load("demo")

    def manifest(name: str, text: str) -> None:
        (tmp_path / name).mkdir()
        (tmp_path / name / "capsule.yaml").write_text(text, encoding="utf-8")

    def receipt(request_id: str) -> str:
        return json.dumps({
            "status": "partial", "metadata": {"partial_reason": "cancelled"},
            "extensions": {demo.FACET: {"request_id": request_id, "replica_id": "r1"}},
        })

    manifest("a", receipt("one"))
    manifest("b", receipt(demo.START_ID))
    manifest("c", '{"status": "succ')
    manifest("d", json.dumps({"status": "success", "extensions": {}}))
    (tmp_path / "e").mkdir()
    one = {"status": "partial", "reason": "cancelled", "request_id": "one", "replica_id": "r1"}
    seen: dict[Path, Any] = {}
    assert demo.read_receipts(tmp_path, seen) == [one]
    (tmp_path / "c" / "capsule.yaml").write_text(receipt("two"), encoding="utf-8")
    assert demo.read_receipts(tmp_path, seen) == [one, one | {"request_id": "two"}]


def test_the_demo_measures_what_its_receipts_cost(tmp_path: Path) -> None:
    demo = _load("demo")

    def receipt(name: str, request_id: str, delay_s: float, extra: bytes = b"") -> None:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "trace.jsonl").write_bytes(extra)
        manifest = folder / "capsule.yaml"
        manifest.write_text(json.dumps({
            "status": "success", "finished_at": "2026-01-01T00:00:00.000000Z",
            "extensions": {demo.FACET: {"request_id": request_id}},
        }), encoding="utf-8")
        written = 1767225600.0 + delay_s  # finished_at, in seconds since the epoch
        os.utime(manifest, (written, written))

    assert demo.receipt_costs(tmp_path) == {"receipts": 0, "unfinished": 0}
    receipt("a", "one", 0.1, b"x" * 100)
    receipt("b", "one", 0.3)
    receipt("c", "after-restart", 0.2)
    receipt("d", "after-restart", 0.2)
    receipt("e", "unknown", 2.0)
    receipt("f", "unknown", 0.2)
    (tmp_path / "killed").mkdir()

    costs = demo.receipt_costs(tmp_path)

    assert (costs["receipts"], costs["unfinished"]) == (6, 1)
    assert (costs["delay_ms_p50"], costs["delay_ms_p95"], costs["delay_ms_max"]) == (
        200.0, 2000.0, 2000.0
    )
    # Only "one": the demo repeats "after-restart" itself, and "unknown" is no id.
    assert costs["ids_with_several_receipts"] == 1
    assert costs["disk_bytes_p50"] >= costs["bytes_p50"] > 0


def test_the_latency_table_compares_medians_of_the_repeats() -> None:
    demo = _load("demo")
    p50 = dict(zip(demo.MODES, ([1.0, 9.0, 2.0], [3.0, 4.0, 3.0], [1.0, 1.0, 1.0]), strict=True))
    table = demo.compare(
        {mode: [{"p50_ms": v, "p95_ms": v * 2} for v in values] for mode, values in p50.items()}
    ).splitlines()
    assert table[2:] == [
        "| no capture | 3 | 2.00 (1.00 to 9.00) | 4.00 (2.00 to 18.00) |  |",
        "| nova capture on the client | 3 | 3.00 (3.00 to 4.00) | 6.00 (6.00 to 8.00) "
        "| +1.00 ms (+50%) |",
        "| receipts in the replica | 3 | 1.00 (1.00 to 1.00) | 2.00 (2.00 to 2.00) "
        "| -1.00 ms (-50%) |",
    ]


def test_a_failed_check_fails_the_demo() -> None:
    check = _load("demo").Checks()
    assert not check.passed  # nothing was checked
    check("one", True)
    assert check.passed
    check("two", False)
    check("three", True)
    assert not check.passed


def test_the_demo_says_that_ray_is_missing(tmp_path: Path) -> None:
    code = (
        "import sys, runpy; sys.modules['ray'] = None; "
        f"sys.argv = ['demo.py', '--out', {str(tmp_path / 'out')!r}]; "
        f"runpy.run_path({str(EXAMPLE / 'demo.py')!r}, run_name='__main__')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path, timeout=60
    )
    assert result.returncode == 77, result.stdout + result.stderr
    assert "Ray Serve is not installed" in result.stdout
    assert not (tmp_path / "out").exists()


def _ray_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The three calls that build_app makes; the deployment's class is handed back."""
    def deployment(**_: Any) -> Any:
        return lambda cls: SimpleNamespace(bind=lambda: cls)

    serve = SimpleNamespace(deployment=deployment)
    monkeypatch.setitem(sys.modules, "ray", SimpleNamespace(serve=serve))
    monkeypatch.syspath_prepend(str(EXAMPLE))


def _status(app: Any, path: str) -> int:
    from starlette.requests import Request

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": json.dumps(client.request_body("synthetic-ok"))
                .encode()}

    scope = {
        "type": "http", "method": "POST", "path": path, "headers": [], "query_string": b"",
        "server": ("127.0.0.1", 8100), "scheme": "http",
    }
    return int(asyncio.run(app()(Request(scope, receive))).status_code)


def test_only_the_application_with_receipts_answers_under_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ray Serve sends /receipts/... to "/" until its proxy knows the route: a 200 from
    there told the demo that the receipts were ready, and its first requests had none."""
    pytest.importorskip("starlette")
    _ray_stub(monkeypatch)
    server = _load("server")
    path = "/v1/chat/completions"
    plain, receipts = server.build_app(), server.build_app(tmp_path / "receipts")
    assert (_status(plain, path), _status(plain, f"/receipts{path}")) == (200, 404)
    assert _status(receipts, f"/receipts{path}") == 200
    from novafabric.adapters.ray_serve import flush

    assert flush(60)
    assert len(list((tmp_path / "receipts").glob("*/capsule.yaml"))) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_the_server_stops_on_sigint_when_it_was_started_with_it_ignored(tmp_path: Path) -> None:
    """As a background shell starts it."""
    code = (
        "import runpy, signal, sys, types; signal.signal(signal.SIGINT, signal.SIG_IGN); "
        "done = lambda **k: None; "
        "serve = types.SimpleNamespace(start=done, run=lambda app, **k: None, "
        "shutdown=lambda: print('serve shut down', flush=True), "
        "deployment=lambda **k: lambda cls: types.SimpleNamespace(bind=lambda: cls)); "
        "sys.modules['ray'] = types.SimpleNamespace(init=done, shutdown=done, serve=serve); "
        f"sys.argv = ['server.py']; runpy.run_path({str(EXAMPLE / 'server.py')!r}, "
        "run_name='__main__')"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, cwd=tmp_path
    )
    try:
        assert process.stdout is not None
        assert "synthetic endpoint on" in process.stdout.readline()
        process.send_signal(signal.SIGINT)
        output, _ = process.communicate(timeout=60)
    finally:
        process.kill()
        process.wait()
    assert (process.returncode, output) == (0, "serve shut down\n")


def test_server_skips_cleanly_without_ray(tmp_path: Path) -> None:
    code = (
        "import sys, runpy; sys.modules['ray'] = None; sys.argv = ['server.py']; "
        f"runpy.run_path({str(EXAMPLE / 'server.py')!r}, run_name='__main__')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Skipping cleanly" in result.stdout


def test_the_server_does_not_let_ray_start_its_workers_with_uv_run(tmp_path: Path) -> None:
    """Under ``uv run``, Ray 2.61.0 starts each worker with ``uv run`` too: where ``uv`` is not
    on the path, no replica starts (seen 2026-12-26). Ray reads the switch when it is imported.
    """
    (tmp_path / "ray").mkdir()
    (tmp_path / "ray" / "__init__.py").write_text(
        "import os\nprint(os.environ.get('RAY_ENABLE_UV_RUN_RUNTIME_ENV'))\nraise ImportError\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("RAY_")}
    result = subprocess.run(
        [sys.executable, str(EXAMPLE / "server.py")],
        capture_output=True, text=True, env=env | {"PYTHONPATH": str(tmp_path)},
        cwd=tmp_path, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == "0"


def test_ray_is_a_requirement_of_the_example_only() -> None:
    lines = (EXAMPLE / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line and not line.startswith("#")] == ["ray[serve]==2.61.0"]
    assert '-r "$here/requirements.txt"' in (EXAMPLE / "clean-install.sh").read_text("utf-8")
    project = tomllib.loads((EXAMPLE.parents[1] / "pyproject.toml").read_text("utf-8"))["project"]
    declared = [*project["dependencies"]]
    for extra in project["optional-dependencies"].values():
        declared += extra
    assert not [name for name in declared if re.match(r"ray(?![\w-])", name)]


@pytest.mark.ray_e2e
def test_the_demo_passes_on_a_real_ray_serve_from_a_built_wheel(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """Not a stand-in: a wheel of this checkout, Ray Serve from PyPI, only a loopback device."""
    if request.config.getoption("markexpr") != "ray_e2e":
        pytest.skip("runs a real Ray Serve and downloads it: select it with -m ray_e2e")
    result = subprocess.run(
        ["bash", str(EXAMPLE / "clean-install.sh"), str(tmp_path / "out")],
        capture_output=True, text=True, timeout=850,
    )
    print(result.stdout, result.stderr[-5000:], sep="\n")
    assert result.returncode == 0
    assert "all checks passed" in result.stdout
