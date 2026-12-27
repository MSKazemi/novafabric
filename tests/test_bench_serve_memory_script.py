"""``scripts/bench_serve_memory.py``: its fixtures, verdicts and table. No large file, no server."""

from __future__ import annotations

import importlib.util
import json
import mmap
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bench_serve_memory.py"
SIZE = 20_000


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_serve_memory", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclass looks its module up
    spec.loader.exec_module(module)
    return module


BENCH = _bench()


@pytest.mark.parametrize("name", list(BENCH.CASES))
def test_a_run_of_each_case_is_answered_as_served(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A route that refused the made-up run would be measured doing nothing."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nova"))
    case = BENCH.CASES[name]
    cap = tmp_path / "runs" / "run-large"
    written = BENCH.write_capsule(cap, case, SIZE)
    assert SIZE <= written < SIZE + 1_000 and BENCH.large_size(cap) == written
    if case.sealed:
        subprocess.run(
            [sys.executable, "-c", BENCH._SEAL, str(cap), str(tmp_path / "key")],
            env=BENCH.child_env(ROOT, tmp_path / "home"), check=True, capture_output=True,
        )
    app = create_app(
        token=BENCH._TOKEN, capsule_dir=cap.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    answer = TestClient(app, base_url="http://127.0.0.1").request(
        case.method, case.path.format(run=cap.name), json=case.body,
        headers={"Authorization": f"Bearer {BENCH._TOKEN}"},
    )
    assert BENCH.outcome(name, answer.status_code, answer.json()) == "served", answer.text


@pytest.mark.parametrize(
    ("name", "status", "body", "said"),
    [
        ("scan-secrets", 200, None, "served"),
        ("scan-secrets", 413, {}, "refused"),
        ("scan-secrets", 500, {}, "failed"),
        ("cost-report", 200, {"totals": None}, "refused"),
        ("cost-report", 200, {"totals": {}}, "served"),
        ("verify", 200, {"valid": True}, "served"),
        ("verify", 200, {"valid": False}, "failed"),
        ("verify", 200, {"sealed": False}, "failed"),
    ],
)
def test_an_answer_that_refuses_the_file_is_not_called_served(
    name: str, status: int, body: Any, said: str
) -> None:
    assert BENCH.outcome(name, status, body) == said


def test_the_measured_process_gets_the_tree_and_a_temporary_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_BYTES", "1")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "runs"))
    env = BENCH.child_env(tmp_path / "old", tmp_path / "home")
    assert env["PYTHONPATH"] == str(tmp_path / "old" / "src")
    assert "NOVA_SERVE_MAX_DIFF_BYTES" not in env and "NOVAFABRIC_CAPSULE_DIR" not in env
    homes = [v for k, v in env.items() if k == "HOME" or k.startswith(("XDG_", "NOVAFABRIC_"))]
    assert len(homes) == 5
    assert all(Path(home).is_relative_to(tmp_path / "home") for home in homes)


def test_a_tree_whose_code_is_not_the_one_imported_is_refused(tmp_path: Path) -> None:
    env = BENCH.child_env(ROOT, tmp_path)
    with pytest.raises(RuntimeError, match="another novafabric"):
        BENCH.describe_tree(tmp_path, env)
    assert BENCH.describe_tree(ROOT, env)["version"]


def _result(label: str, added: list[float], outcome: str, status: int) -> dict[str, Any]:
    repeats = [{"added_mb": a, "outcome": outcome, "status": status} for a in added]
    return {
        "label": label, "mode": "shared", "repeats": len(added),
        "machine": {"python": "3.12", "memory_mb": 32_000},
        "tree": {"version": "1.0", "revision": None},
        "rows": [{"route": "verify", "asked_bytes": 12_000_000, "repeats": repeats}],
    }


def test_the_table_puts_before_and_after_side_by_side() -> None:
    before = _result("before", [220.0, 210.5, 230.0], "served", 200)
    after = _result("after", [1.0, 0.0, 2.0], "refused", 413)
    text = BENCH.table(after, before)
    assert (
        "| verify | 12 | 220 (210.5 to 230) | served (200) | 1 (0 to 2) | refused (413) |" in text
    )
    after["rows"].append({"route": "x", "asked_bytes": 1_000_000, "repeats": [], "error": "died"})
    assert "| x | 1 | not measured |  | error | see the JSON file |" in BENCH.table(after, before)


def test_a_server_that_does_not_start_is_an_error_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(BENCH, "_SERVER", "raise SystemExit(3)")
    row = BENCH.run_case("outputs-text", SIZE, 1, ROOT, tmp_path / "case", local=False)
    assert "exited with 3" in row["error"]


#: Stands in for ``nova serve``: a request about the large run takes 60 MB (30 and a copy) and gives it back.
_STAND_IN = """
import os, socket, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        run = self.path.split("/")[3]
        body = open(f"{sys.argv[1]}/runs/{run}/outputs/large.txt", "rb").read()
        if run == "run-large":
            bytearray(os.urandom(1) * 30_000_000)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)
server = HTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
server.socket = socket.socket(fileno=int(sys.argv[2]))
server.server_activate()
server.serve_forever()
"""


def test_one_request_is_measured_in_a_fresh_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not os.path.exists("/proc/self/clear_refs"):
        pytest.skip("needs Linux")
    monkeypatch.setattr(BENCH, "_SERVER", _STAND_IN)
    row = BENCH.run_case("outputs-text", SIZE, 2, ROOT, tmp_path / "case", local=False)
    assert "error" not in row, row
    assert [r["outcome"] for r in row["repeats"]] == ["served", "served"]
    assert all(40 < r["added_mb"] < 90 for r in row["repeats"]), row
    assert (tmp_path / "case" / "run-large").is_dir()  # put back for the next repeat


def test_the_port_is_held_until_the_server_has_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another server on the port would answer 401, or be the one that is measured."""
    if not os.path.exists("/proc/self/clear_refs"):
        pytest.skip("needs Linux")
    taken: list[str] = []
    popen = subprocess.Popen

    def start(command: list[str], **kwargs: Any) -> Any:
        held = socket.socket(fileno=os.dup(int(command[4])))
        with held, socket.socket() as other:
            with pytest.raises(OSError):
                other.bind(held.getsockname())
        taken.append(command[4])
        return popen(command, **kwargs)

    monkeypatch.setattr(BENCH, "_SERVER", _STAND_IN)
    monkeypatch.setattr(BENCH.subprocess, "Popen", start)
    row = BENCH.run_case("outputs-text", SIZE, 1, ROOT, tmp_path / "case", local=False)
    assert taken and "error" not in row, row


def test_the_peak_counts_memory_the_server_has_given_back() -> None:
    """The reset and the reading, on this process instead of a server."""
    if not os.path.exists("/proc/self/clear_refs"):
        pytest.skip("needs Linux")
    size = 64 * 1024 * 1024
    Path("/proc/self/clear_refs").write_text("5", encoding="ascii")
    before = BENCH._status_bytes(os.getpid(), "VmRSS")
    # An anonymous mapping, not a bytearray: a large test process has freed pages that are
    # still resident, and an allocation served from them does not raise the peak at all.
    with mmap.mmap(-1, size) as held:
        for offset in range(0, size, mmap.PAGESIZE):
            held[offset] = 1
    # The margin is for the kernel's per-CPU memory counters, which lag by some MB.
    assert BENCH._status_bytes(os.getpid(), "VmHWM") - before > size * 3 // 4


@pytest.mark.parametrize(
    "extra",
    [["--repeats", "0"], ["--size-mb", "0"], ["--size-mb", "x"], ["--route", "none"],
     ["--tree", "/nonexistent"], ["--before", "/nonexistent.json"]],
)
def test_unusable_arguments_are_refused_before_a_server_starts(
    extra: list[str], tmp_path: Path
) -> None:
    with pytest.raises(SystemExit) as refused:
        BENCH.main(["--tree", str(ROOT), "--out", str(tmp_path / "out"), *extra])
    assert refused.value.code == 2


def test_the_result_is_written_as_json_and_a_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    once = {"added_mb": 3.0, "outcome": "served", "status": 200}
    monkeypatch.setattr(
        BENCH, "run_case",
        lambda name, size, repeats, tree, work, *, local: {
            "route": name, "asked_bytes": size, "repeats": [once] * repeats},
    )
    out = tmp_path / "v1.2.3"
    assert BENCH.main(["--tree", str(ROOT), "--out", str(out), "--size-mb", "12", "200"]) == 0
    result = json.loads((tmp_path / "v1.2.3.json").read_text())
    assert [r["asked_bytes"] for r in result["rows"] if r["route"] == "run-lineage"] == [
        7_500_000, 12_000_000, 200_000_000]
    assert all(len(r["repeats"]) == 3 for r in result["rows"])
    assert (tmp_path / "v1.2.3.md").read_text().count("\n| ") == len(result["rows"])
