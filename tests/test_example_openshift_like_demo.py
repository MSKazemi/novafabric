"""examples/openshift-like-demo: a SIMULATED investigation, verified offline.

Runs the real CLI. No cluster and no network are involved.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-openshift-like-demo")

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "openshift-like-demo"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("openshift_like_demo_run", EXAMPLE / "run.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def demo() -> ModuleType:
    return _load()


@pytest.fixture(scope="module")
def report(demo: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    result: dict[str, Any] = demo.run(tmp_path_factory.mktemp("openshift-like") / "out")
    return result


def test_the_genuine_bundle_verifies_and_both_altered_ones_do_not(
    demo: ModuleType, report: dict[str, Any]
) -> None:
    codes = {name: entry["exit_code"] for name, entry in report["bundles"].items()}

    assert codes == {"genuine": 0, "tampered": 1, "resigned": 1}
    assert demo.passed(report)


def test_an_independent_verify_needs_only_the_bundle_and_the_key(
    report: dict[str, Any],
) -> None:
    def verify(name: str) -> int:
        bundle = report["bundles"][name]["file"]
        key = report["trusted_public_key"]
        return CliRunner().invoke(app, ["verify", "--public-key", key, bundle]).exit_code

    assert verify("genuine") == 0
    assert verify("tampered") == 1


def test_the_one_tool_call_is_recorded_and_bound_to_the_simulated_audit_id(
    report: dict[str, Any],
) -> None:
    with zipfile.ZipFile(report["bundles"]["genuine"]["file"]) as bundle:
        (line,) = bundle.read("run-capsule/tool-calls.jsonl").splitlines()
    record = json.loads(line)

    assert record["tool_name"] == "pods_list"
    assert record["mcp"]["server_name"] == "simulated-openshift-like-cluster"
    assert "SIMULATED" in json.dumps(record["result"])
    (call,) = report["audit"]["calls"]
    assert call["audit_ids"] == ["5a1ab1e0-0000-4000-8000-000000000001"]
    assert call["authorization"] == "allowed"
    assert report["audit"]["statement_with_altered_log"] == "INVALID"


def test_the_report_and_every_fixture_say_simulated(report: dict[str, Any]) -> None:
    assert report["label"] == "SIMULATED"
    assert any("no real OpenShift" in item for item in report["not_covered"])
    for path in [EXAMPLE / "README.md", *(EXAMPLE / "fixtures").iterdir()]:
        assert "SIMULATED" in path.read_text(encoding="utf-8"), path.name


def test_an_existing_output_directory_is_refused(demo: ModuleType, tmp_path: Path) -> None:
    assert demo.main([str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())


#: Loaded as ``sitecustomize`` by every Python process of the run (the capture loader runs
#: the one it shadows). It refuses, and writes down, anything that leaves this machine.
_NETWORK_GUARD = """\
import os, socket

def _refuse_outside(host):
    if str(host) in ("127.0.0.1", "::1", "localhost", "None", ""):
        return
    with open(os.environ["GUARD_REFUSED"], "a") as log:
        log.write(str(host) + "\\n")
    raise OSError("refused by the test: " + str(host))

def _guard(method, address_at):
    def guarded(sock, *args):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            _refuse_outside(args[address_at][0])
        return method(sock, *args)
    return guarded

socket.socket.connect = _guard(socket.socket.connect, 0)
socket.socket.connect_ex = _guard(socket.socket.connect_ex, 0)
socket.socket.sendto = _guard(socket.socket.sendto, -1)
_resolve = socket.getaddrinfo

def _guarded_resolve(host, *args, **kwargs):
    _refuse_outside(host)
    return _resolve(host, *args, **kwargs)

socket.getaddrinfo = _guarded_resolve
with open(os.environ["GUARD_LOADED"], "a") as log:
    log.write(str(os.getpid()) + "\\n")
"""


def _plant(fixtures: Path, token: str) -> None:
    """Put *token* where a real export could carry one: fields the evidence does not use."""
    audit = fixtures / "audit.jsonl"
    events = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    for event in events:
        event.setdefault("annotations", {})["demo.novafabric.ai/header"] = f"Bearer {token}"
        event["requestObject"] = {"token": token}
    audit.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    trace = fixtures / "otlp-trace.json"
    document = json.loads(trace.read_text(encoding="utf-8"))
    span = document["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"] = [
        *span.get("attributes", []),
        # Not "http.*": the binding reads such a span as a request without an audit ID.
        {"key": "demo.novafabric.ai/authorization", "value": {"stringValue": token}},
    ]
    trace.write_text(json.dumps(document), encoding="utf-8")


def _contents(root: Path) -> dict[str, bytes]:
    """Every file under *root*, the members of the zips included."""
    found: dict[str, bytes] = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        name = path.relative_to(root).as_posix()
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as bundle:
                for member in bundle.namelist():
                    found[f"{name}!{member}"] = bundle.read(member)
        else:
            found[name] = path.read_bytes()
    return found


def test_a_planted_token_stays_out_of_the_evidence_and_nothing_leaves_the_machine(
    demo: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "sha256~" + "Zq9x" * 10  # built from pieces, the shape of a cluster token
    fixtures = tmp_path / "fixtures"
    shutil.copytree(EXAMPLE / "fixtures", fixtures)
    _plant(fixtures, token)
    monkeypatch.setattr(demo, "FIXTURES", fixtures)
    guard = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(_NETWORK_GUARD, encoding="utf-8")
    refused, loaded = tmp_path / "refused.log", tmp_path / "loaded.log"
    monkeypatch.setenv("GUARD_REFUSED", str(refused))
    monkeypatch.setenv("GUARD_LOADED", str(loaded))
    paths = [str(guard), *filter(None, [os.environ.get("PYTHONPATH")])]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    monkeypatch.setenv("KUBE_BEARER_TOKEN", token)

    def no_socket(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("this process tried to connect")

    monkeypatch.setattr(socket.socket, "connect", no_socket)  # the in-process half
    out = tmp_path / "out"

    result = demo.run(out)

    assert demo.passed(result)
    assert loaded.read_text().split(), "the guard loaded in no child, so it proves nothing"
    assert not refused.exists(), refused.read_text()
    held = _contents(out)
    assert token.encode() in held["sources/audit.jsonl"]  # planted, and it is the input
    leaked = [
        name for name, data in held.items()
        if token.encode() in data and not name.startswith("sources/")
    ]
    assert leaked == []
