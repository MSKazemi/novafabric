#!/usr/bin/env python3
"""Qualify one TypeScript agent end to end: agent -> OTLP ingest -> capsule -> offline check.

    python examples/typescript-ai-sdk/run.py OUTPUT_DIR

Needs Node 22.6 or later with npm, and ``novafabric[serve]`` in this Python. ``npm ci``
downloads the locked packages; every later step uses loopback only, and the verification
steps run with sockets disabled. The agent, its model and its data are synthetic, and no API
key is read. Exit codes: 0 only when every step passed, 1 when one did not, 2 for a usage
error, 77 when Node or npm is missing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml

HERE = Path(__file__).resolve().parent
AGENT_FILES = ("agent.mts", "package.json", "package-lock.json")
MIN_NODE = (22, 6)
#: Heap cap for the agent and time limit for each step: the run is bounded, not just measured.
AGENT_HEAP_MIB = 256
STEP_TIMEOUT_S = 300
#: Every value the agent sent or received that must not reach a capsule by default.
CANARIES = tuple(
    f"CANARY-{name}".encode()
    for name in ("SYSTEM", "PROMPT", "ARG", "RESULT", "ANSWER", "ERROR", "PARTIAL")
)
#: Scenario -> (capsule status, model-call statuses, tool-call statuses).
EXPECTED = {
    "tool-turn": ("success", ["success", "success"], ["success"]),
    "tool-error": ("partial", ["success", "success"], ["error"]),
    "cut-stream": ("partial", ["error"], []),
}
#: Passed through; everything else in the caller's environment is withheld, so a provider
#: key or NovaFabric setting is neither used nor seen.
_PASSED_ENV = ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "LD_LIBRARY_PATH")
_NPM_ENV = ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS")
#: Runs the nova CLI in a process that cannot open a connection.
_OFFLINE_NOVA = """
import runpy, socket, sys
def refuse(*args, **kwargs):
    raise RuntimeError("offline check: a network connection was attempted")
socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = refuse
try:
    socket.create_connection(("127.0.0.1", 9))
except RuntimeError:
    pass
else:
    sys.exit("offline check: sockets are not disabled")
sys.argv[0] = "nova"
runpy.run_module("novafabric.cli.main", run_name="__main__")
"""

#: ``agent(mode, env)`` runs the agent with telemetry ``off`` or ``on`` and returns its ledger.
Agent = Callable[[str, dict[str, str]], dict[str, Any]]


class StepFailedError(Exception):
    """A step did not do what it had to; nothing after it is run."""


def _require(condition: object, message: str) -> None:
    if not condition:
        raise StepFailedError(message)


def _environment(home: Path, *extra: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in (*_PASSED_ENV, *extra) if name in os.environ}
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env[name] = str(home)
    env["TMPDIR"] = str(home)
    env["NOVAFABRIC_HOME"] = str(home / "nova")
    return env


def _run(command: list[object], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [str(part) for part in command],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=STEP_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise StepFailedError(f"{command[0]} did not finish in {STEP_TIMEOUT_S} s") from exc


def _output(done: subprocess.CompletedProcess[str], what: str) -> str:
    detail = (done.stderr or done.stdout)[-2000:]
    _require(done.returncode == 0, f"{what} exited {done.returncode}: {detail}")
    return done.stdout


def node_version(node: str) -> tuple[int, int]:
    done = subprocess.run([node, "--version"], capture_output=True, text=True, check=False)
    match = re.match(r"v(\d+)\.(\d+)\.", done.stdout)
    return (int(match[1]), int(match[2])) if match else (0, 0)


def install_agent(node: str, npm: str, work: Path) -> Agent:
    """Install the locked packages in *work* (never in the checkout) and return the agent."""
    project = work / "agent"
    project.mkdir()
    for name in AGENT_FILES:
        shutil.copy(HERE / name, project / name)
    home = work / "npm-home"
    home.mkdir()
    # `npm ci` fails when the lockfile and package.json disagree or an integrity hash is wrong.
    _output(
        _run(
            [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
            _environment(home, *_NPM_ENV),
            project,
        ),
        "npm ci",
    )

    def agent(mode: str, env: dict[str, str]) -> dict[str, Any]:
        command: list[object] = [
            node,
            f"--max-old-space-size={AGENT_HEAP_MIB}",
            "--experimental-strip-types",
            "agent.mts",
            mode,
        ]
        out = _output(_run(command, env, project), f"the agent (telemetry {mode})")
        ledger: dict[str, Any] = json.loads(out.strip().splitlines()[-1])
        return ledger

    return agent


class _Server:
    """``nova serve`` on a free loopback port, stopped on exit."""

    def __init__(self, env: dict[str, str], capsules: Path, work: Path) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port: int = probe.getsockname()[1]
        self._token_file = Path(env["NOVAFABRIC_HOME"]) / ".serve-token"
        self._log_path = work / "serve.log"
        self._command = [
            sys.executable, "-m", "novafabric.cli.main", "serve", "--experimental",
            "--no-browser", "--port", str(self.port), "--capsule-dir", str(capsules),
        ]  # fmt: skip
        self._env, self._cwd = env, work

    def __enter__(self) -> _Server:
        with self._log_path.open("wb") as log:
            self._process = subprocess.Popen(
                self._command,
                env=self._env,
                cwd=self._cwd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        try:
            self._wait()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _wait(self) -> None:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            _require(self._process.poll() is None, f"nova serve stopped: {self._tail()}")
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                time.sleep(0.2)
        raise StepFailedError(f"nova serve did not start in 120 s: {self._tail()}")

    def _tail(self) -> str:
        return self._log_path.read_text(encoding="utf-8", errors="replace")[-2000:]

    def agent_env(self, env: dict[str, str]) -> dict[str, str]:
        return {
            **env,
            "NOVA_OTLP_URL": f"http://127.0.0.1:{self.port}/api/otlp/v1/traces",
            "NOVA_OTLP_TOKEN": self._token_file.read_text(encoding="utf-8").strip(),
        }

    def __exit__(self, *_exc: object) -> None:
        self._process.terminate()
        try:
            self._process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()


def _capsules(directory: Path) -> list[Path]:
    """Finished capsules, oldest first: run ids are ULIDs and the agent sends one at a time."""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if (p / "capsule.yaml").is_file())


def _records(capsule: Path, stream: str) -> list[dict[str, Any]]:
    path = capsule / stream
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def check_ledger(ledger: dict[str, Any], mode: str) -> None:
    """The agent did what each scenario needs, whatever its telemetry says."""
    _require(ledger["telemetry"] == mode, f"asked for telemetry {mode}")
    _require(ledger["refused_connections"] == [], "the agent tried to leave loopback")
    ran = {s["name"]: (s["model_requests"], s["tool_bodies_run"]) for s in ledger["scenarios"]}
    wanted = {name: (len(models), len(tools)) for name, (_, models, tools) in EXPECTED.items()}
    _require(ran == wanted, f"the agent ran {ran}, expected {wanted}")


def _withheld(calls: list[dict[str, Any]]) -> bool:
    return any(call.get("otlp.content_withheld") for call in calls)


def check_capsule(capsule: Path, scenario: str) -> None:
    """The capsule states the scenario's outcome and holds none of its content."""
    manifest = _bounded_yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    status, models, tools = EXPECTED[scenario]
    model_calls = _records(capsule, "model-calls.jsonl")
    found = (
        manifest["status"],
        [call["status"] for call in model_calls],
        [call["status"] for call in _records(capsule, "tool-calls.jsonl")],
    )
    _require(found == (status, models, tools), f"{scenario}: the capsule states {found}")
    _require(manifest["capture_mode"] == "otel-import", f"{scenario}: not marked as an import")
    # Withheld fields are listed, so an absent canary means withheld, not never sent.
    _require(
        _withheld(model_calls),
        f"{scenario}: no withheld content is listed",
    )
    for path in sorted(capsule.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            leaked = [c.decode() for c in CANARIES if c in data]
            _require(not leaked, f"{scenario}: {path.name} holds {leaked}")


def check_capsules(capsules: list[Path], names: list[str]) -> dict[str, Path]:
    """One checked capsule per scenario, in the order the agent ran them."""
    _require(len(capsules) == len(names), f"{len(capsules)} capsules for {len(names)} runs")
    by_name = dict(zip(names, capsules, strict=True))
    for name, capsule in by_name.items():
        check_capsule(capsule, name)
    return by_name


def _tamper(data: bytes) -> bytes:
    changed = data.replace(b'"status":"error"', b'"status":"success"')
    _require(changed != data, "nothing to tamper with: no failed tool call is recorded")
    return changed


def _tampered_bundle(source: Path, target: Path) -> None:
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w") as dst:
        members = {name: src.read(name) for name in src.namelist()}
        (stream,) = [name for name in members if name.endswith("/tool-calls.jsonl")]
        members[stream] = _tamper(members[stream])
        for name, data in members.items():
            dst.writestr(name, data)


def qualify(out: Path, work: Path, agent: Agent, report: dict[str, Any]) -> None:
    """Run every step in order, filling *report*; raises ``StepFailedError`` at the first miss."""
    steps: list[str] = report["steps_passed"]
    env = _environment(work / "home")
    home = Path(env["NOVAFABRIC_HOME"])
    home.mkdir(parents=True)
    capsules_dir = out / "capsules"

    def nova(*args: object, offline: bool = False) -> subprocess.CompletedProcess[str]:
        how = ["-c", _OFFLINE_NOVA] if offline else ["-m", "novafabric.cli.main"]
        return _run([sys.executable, *how, *args], env, work)

    _output(nova("init"), "nova init")
    _output(nova("seal", "init"), "nova seal init")
    steps.append("signing keys created for this run only")

    with _Server(env, capsules_dir, work) as server:
        agent_env = server.agent_env(env)
        baseline = agent("off", agent_env)
        check_ledger(baseline, "off")
        _require(_capsules(capsules_dir) == [], "a capsule appeared with telemetry off")
        steps.append("agent ran with telemetry off: no capsule")
        captured = agent("on", agent_env)
        check_ledger(captured, "on")
    report["agent"] = {"telemetry_off": baseline, "telemetry_on": captured}
    steps.append("agent ran with telemetry on, loopback only")

    capsules = _capsules(capsules_dir)
    names = [scenario["name"] for scenario in captured["scenarios"]]
    by_name = check_capsules(capsules, names)
    report["capsules"] = {name: capsule.name for name, capsule in by_name.items()}
    report["capsule_bytes"] = {
        name: sum(p.stat().st_size for p in capsule.rglob("*") if p.is_file())
        for name, capsule in by_name.items()
    }
    steps.append("capsules match the agent's own count and hold no content")

    ca = home / "keys" / "novaseal" / "ca.crt.pem"
    for name, capsule in by_name.items():
        verified = nova("verify", "--json", "--ca-bundle", ca, capsule, offline=True)
        verdict = json.loads(_output(verified, f"nova verify ({name})"))
        _require(verdict["valid"] and verdict["capsule_binding_ok"], f"{name}: {verdict}")
    steps.append("nova verify accepts every sealed capsule offline")

    altered = work / "altered" / by_name["tool-error"].name
    shutil.copytree(by_name["tool-error"], altered)
    calls = altered / "tool-calls.jsonl"
    calls.write_bytes(_tamper(calls.read_bytes()))
    refused = nova("verify", "--json", "--ca-bundle", ca, altered, offline=True)
    _require(refused.returncode == 1, f"altered capsule: nova verify exited {refused.returncode}")
    _require(json.loads(refused.stdout)["valid"] is False, "altered capsule: reported valid")
    steps.append("nova verify rejects a capsule altered after sealing")

    key = home / "keys" / "signing_key.pem"
    bundle = out / "evidence.zip"
    _output(
        nova("export-evidence", by_name["tool-error"], "--key", key, "--output", bundle),
        "nova export-evidence",
    )
    public_key = out / "bundle-public-key.pem"
    shutil.copy(home / "keys" / "signing_key.pub.pem", public_key)
    check = ["verify", "--public-key", public_key]
    _output(nova(*check, bundle, offline=True), "nova verify (Evidence Bundle)")
    tampered = out / "evidence-tampered.zip"
    _tampered_bundle(bundle, tampered)
    code = nova(*check, tampered, offline=True).returncode
    _require(code == 1, f"altered Evidence Bundle: nova verify exited {code}")
    steps.append("the Evidence Bundle verifies offline and an altered one does not")

    stated = json.loads(
        _output(
            nova("evidence", "completeness", by_name["tool-turn"], "--coverage", offline=True),
            "nova evidence completeness",
        )
    )
    _require(stated["capture_mode"] == "otel-import", "completeness: not reported as an import")
    _require(stated["not_captured"], "completeness: the limits of an import are not stated")
    report["not_captured"] = stated["not_captured"]
    steps.append("the completeness report states what this path does not capture")


def main(argv: list[str]) -> int:
    if len(argv) != 1 or Path(argv[0]).exists():
        sys.stderr.write("usage: run.py OUTPUT_DIR (a directory that does not exist)\n")
        return 2
    node, npm = shutil.which("node"), shutil.which("npm")
    if node is None or npm is None or node_version(node) < MIN_NODE:
        wanted = ".".join(map(str, MIN_NODE))
        sys.stderr.write(f"skipped: this example needs Node {wanted} or later and npm\n")
        return 77
    out = Path(argv[0]).resolve()
    out.mkdir(parents=True)
    report: dict[str, Any] = {"synthetic": True, "passed": False, "steps_passed": []}
    try:
        # The signing keys, the server token and node_modules go away with this directory.
        with tempfile.TemporaryDirectory(prefix="nova-ts-") as scratch:
            agent = install_agent(node, npm, Path(scratch))
            report["steps_passed"].append("npm ci installed the locked packages")
            qualify(out, Path(scratch), agent, report)
        report["passed"] = True
    except StepFailedError as exc:
        report["failed"] = str(exc)
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
