"""A mocked replay is ``faithful`` only on positive evidence (ADR-0321 amendment).

``nova capture`` runs a real process, ``nova replay --require-faithful`` re-runs it.
"No live call was counted" is not evidence: the launched process must be a Python
interpreter whose observers reported in, and something beyond the exit code must have
been compared.

The start markers are directories the workload creates itself (``os.mkdir`` /
``mkdir``): they are not file effects, and they are not read from NovaFabric, so a test
can tell "the workload ran and the verdict is not faithful" from "nothing ran".
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

MARK = 'import os; os.mkdir(os.path.join(os.environ["EV_MARKS"], str(os.getpid())))\n'


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    for var in ("FORCE_COLOR", "COLORTERM"):
        monkeypatch.delenv(var, raising=False)
    paths = {name: tmp_path / name for name in ("work", "runs", "replays", "marks")}
    for path in paths.values():
        path.mkdir()
    monkeypatch.chdir(paths["work"])
    monkeypatch.setenv("EV_MARKS", str(paths["marks"]))
    return paths


def _script(box: dict[str, Path], body: str, name: str = "agent.py") -> str:
    script = box["work"] / name
    script.write_text(MARK + body)
    return str(script)


def _marks(box: dict[str, Path]) -> int:
    count = len(list(box["marks"].iterdir()))
    for mark in box["marks"].iterdir():
        mark.rmdir()
    return count


def _capture(box: dict[str, Path], *command: str) -> Path:
    result = runner.invoke(app, ["capture", "--output-dir", str(box["runs"]), *command])
    capsules = [p for p in box["runs"].iterdir() if (p / "capsule.yaml").exists()]
    assert len(capsules) == 1, result.output
    assert _marks(box) >= 0
    return capsules[0]


def _replay(box: dict[str, Path], capsule: Path, *args: str) -> tuple[Any, dict[str, Any]]:
    result = runner.invoke(
        app,
        ["replay", str(capsule), "-o", str(box["replays"]), "--require-faithful", *args],
    )
    (replay_dir,) = list(box["replays"].iterdir())
    return result, yaml.safe_load((replay_dir / "replay_result.yaml").read_text())


def _check(replay: dict[str, Any], name: str) -> dict[str, Any]:
    (check,) = [c for c in replay["fidelity"]["checks"] if c["name"] == name]
    return check


def _assert_not_compared(result: Any, replay: dict[str, Any], check: str) -> None:
    fidelity = replay["fidelity"]
    differing = [(c["name"], c.get("note")) for c in fidelity["checks"] if c.get("equal") is False]
    assert fidelity["verdict"] == "not_compared", (differing, fidelity)
    assert _check(replay, check)["equal"] is None, fidelity
    assert result.exit_code == 4, result.output
    assert "fidelity: not_compared" in result.output
    assert check in result.output


# ── the launched process was not observed ────────────────────────────────────


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_command_that_is_not_python_is_not_faithful(box: dict[str, Path]) -> None:
    capsule = _capture(box, "bash", "-c", 'mkdir "$EV_MARKS/$$"; echo hi')
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1  # the workload did run
    assert replay["status"] == "success"
    _assert_not_compared(result, replay, "observation")


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
@pytest.mark.parametrize("shell", [
    "{py} {script}; true",  # the Python process is a child of the shell
    "true; {py} {script}",  # the shell replaces itself with Python after other work
])
def test_python_started_by_a_shell_is_not_faithful(
    box: dict[str, Path], shell: str
) -> None:
    script = _script(box, "print('done')\n")
    capsule = _capture(box, "sh", "-c", shell.format(py=sys.executable, script=script))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    assert replay["status"] == "success"
    _assert_not_compared(result, replay, "observation")
    assert replay["replay_contract"]["network_observation_coverage"] == "partial"
    assert "a lower bound" in result.output


def test_python_without_the_site_hooks_is_not_faithful(box: dict[str, Path]) -> None:
    """``python -I`` skips the replay's hooks; the Python child it starts is not the
    launched process, although it reports in."""
    child = _script(box, "print('done')\n", "child.py")
    parent = _script(
        box, "import subprocess, sys\nsubprocess.run([sys.executable, sys.argv[1]], check=True)\n"
    )
    capsule = _capture(box, sys.executable, "-I", parent, child)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 2
    _assert_not_compared(result, replay, "observation")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_wrappers_own_connection_is_never_covered_by_its_python_childs_report(
    box: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sentinel control: a listener this test owns counts what the shell connects to
    before it replaces itself with Python. The replay counts no connection at all."""
    with socket.create_server(("127.0.0.1", 0)) as sentinel:
        sentinel.settimeout(5)
        monkeypatch.setenv("EV_PORT", str(sentinel.getsockname()[1]))
        script = _script(box, "print('done')\n")
        connect = "exec 3<>/dev/tcp/127.0.0.1/$EV_PORT"
        capsule = _capture(box, "bash", "-c", f"{connect}; exec {sys.executable} {script}")
        sentinel.accept()[0].close()  # the capture run
        result, replay = _replay(box, capsule)
        sentinel.accept()[0].close()  # the replay reached it: seen only by the sentinel
    assert _marks(box) == 1
    assert replay["replay_contract"]["network_connections_live"] == 0
    _assert_not_compared(result, replay, "observation")


# ── nothing was compared ─────────────────────────────────────────────────────


def test_a_replay_that_exits_before_doing_anything_is_not_faithful(
    box: dict[str, Path]
) -> None:
    script = _script(box, (
        "import sys\n"
        "if os.environ.get('NOVAFABRIC_REPLAY_MODE'):\n"
        "    sys.exit(0)\n"
        "open('out.txt', 'w').write('result')\n"
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1  # it started, and stopped there
    assert replay["status"] == "success"
    _assert_not_compared(result, replay, "file_effects")
    assert _check(replay, "outcome_evidence")["equal"] is None


def test_a_workload_with_nothing_to_compare_is_not_faithful(box: dict[str, Path]) -> None:
    capsule = _capture(box, sys.executable, _script(box, ""))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    _assert_not_compared(result, replay, "outcome_evidence")


# ── a random temporary name is never written again ───────────────────────────


def test_the_stdlib_probe_of_the_temporary_directory_is_excluded_by_rule(
    box: dict[str, Path]
) -> None:
    """``tempfile`` writes a constant to a random name to see that it can."""
    capsule = _capture(box, sys.executable, _script(
        box, "import tempfile\ntempfile.tempdir = None\ntempfile.gettempdir()\nprint('42')\n"
    ))
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    check = _check(replay, "file_effects")
    assert (check["equal"], check["finding"]) == (True, "no_file_effects"), check
    assert {e["rule"] for e in check["excluded"]} == {"stdlib_tempdir_probe"}
    assert result.exit_code == 0, result.output
    assert "stdlib_tempdir_probe" in result.output


@pytest.mark.parametrize("scratch", [
    # created then deleted, with real content and an ordinary name
    "open('result.dat', 'w').write('real'); os.remove('result.dat')",
    "open('run.tmp', 'w').write('real'); os.remove('run.tmp')",
    # random temporary names, deleted or left behind
    "fd, name = tempfile.mkstemp(); os.write(fd, b'x'); os.close(fd); os.remove(name)",
    "fd, name = tempfile.mkstemp(dir='.'); os.write(fd, b'x'); os.close(fd)",
    "with tempfile.TemporaryDirectory() as d: open(os.path.join(d, 'a'), 'w').write('x')",
    "with tempfile.NamedTemporaryFile('w') as f: f.write('x')",
    "with tempfile.TemporaryFile('w') as f: f.write('x')",
])
def test_nothing_is_excluded_for_its_name_or_for_being_deleted(
    box: dict[str, Path], scratch: str
) -> None:
    capsule = _capture(box, sys.executable, _script(
        box, f"import tempfile\n{scratch}\nprint('answer 42')\n"
    ))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    _assert_not_compared(result, replay, "file_effects")


@pytest.mark.parametrize("effect", [
    # a leftover of the capture, opened again and not written
    "open('log.txt', 'a').close()",
    # an exclusive create that fails on the capture's leftover
    "try:\n    open('log.txt', 'x').close()\nexcept FileExistsError:\n    pass",
])
def test_a_capture_leftover_the_replay_does_not_write_is_not_compared(
    box: dict[str, Path], effect: str
) -> None:
    script = _script(box, (
        f"if not {REPLAYING}:\n"
        "    open('log.txt', 'w').write('row')\n"
        "else:\n"
        + "".join(f"    {line}\n" for line in effect.split("\n"))
        + "print('done')\n"
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    _assert_not_compared(result, replay, "file_effects")


_INSERT = (
    "import sqlite3\n"
    "db = sqlite3.connect('rows.db')\n"
    "db.execute('create table if not exists t (v)')\n"
    "db.execute('insert into t values (1)')\n"
    "db.commit()\ndb.close()\n"
)


@pytest.mark.parametrize("repeat,verdict", [(True, "diverged"), (False, "not_compared")])
def test_rows_written_through_sqlite3_are_not_passed(
    box: dict[str, Path], repeat: bool, verdict: str
) -> None:
    """The rows come from C code; the connection is what is observed. Repeating the
    insert changes the file; not repeating it leaves it uncompared."""
    body = _INSERT if repeat else (
        f"if not {REPLAYING}:\n" + "".join(f"    {x}\n" for x in _INSERT.splitlines())
    )
    capsule = _capture(box, sys.executable, _script(box, body + "print('done')\n"))
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == verdict, replay["fidelity"]
    assert result.exit_code == 4, result.output


@pytest.mark.parametrize("effect", [
    "os.truncate('data.bin', 0)",
    "os.rename('data.bin', 'data.old')",
    "os.remove('data.bin')",
])
def test_a_change_to_an_existing_file_that_the_replay_skips_is_not_compared(
    box: dict[str, Path], effect: str
) -> None:
    (box["work"] / "data.bin").write_text("abc")
    script = _script(box, f"if not {REPLAYING}:\n    {effect}\nprint('done')\n")
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    _assert_not_compared(result, replay, "file_effects")


# ── recorded content the replay never wrote again ────────────────────────────


def test_an_empty_lock_file_does_not_hide_a_report_that_was_never_written(
    box: dict[str, Path]
) -> None:
    script = _script(box, (
        "import sys\n"
        "open('run.lock', 'w').close()\n"
        "print('start')\n"
        f"if {REPLAYING}:\n"
        "    sys.exit(0)\n"
        "open('report.txt', 'w').write('result')\n"
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    _assert_not_compared(result, replay, "file_effects")


@pytest.mark.usefixtures("result_values_kept")
def test_a_partial_comparison_is_not_compared(box: dict[str, Path]) -> None:
    script = _script(box, (
        "import sys\n"
        "open('out.json', 'w').write('x')\n"
        "print('start')\n"
        f"if {REPLAYING}:\n"
        "    sys.exit(0)\n"
        "open('report.txt', 'w').write('result')\n"
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    _assert_not_compared(result, replay, "file_effects")
    check = _check(replay, "file_effects")
    assert (check["finding"], check["uncompared_files"], check["replayed"]) == (
        "not_observed", 1, 1,
    )
    assert "report.txt" in " ".join(result.output.split())


def test_a_complete_comparison_is_faithful(box: dict[str, Path]) -> None:
    script = _script(box, "open('report.txt', 'w').write('result')\nprint('done')\n")
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    check = _check(replay, "file_effects")
    assert (check["equal"], check["finding"], check["recorded"], check["replayed"]) == (
        True, "matched", 1, 1,
    )
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("value,verdict", [("42", "faithful"), ("WRONG", "diverged")])
@pytest.mark.usefixtures("result_values_kept")
def test_an_atomic_write_is_compared_at_its_target(
    box: dict[str, Path], value: str, verdict: str
) -> None:
    """The moved name is excluded by rule; the file is compared where it went."""
    script = _script(box, (
        f"value = {value!r} if {REPLAYING} else '42'\n"
        "open('out.tmp', 'w').write(value)\n"
        "os.replace('out.tmp', 'out.txt')\n"
        "print('saved')\n"
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == verdict, replay["fidelity"]
    check = _check(replay, "file_effects")
    assert check["excluded"] == [
        {"path": "out.tmp", "rule": "moved_to_compared_file", "to": "out.txt"}
    ]
    assert result.exit_code == (0 if verdict == "faithful" else 4), result.output


@pytest.mark.parametrize("removal,verdict", [
    ("pathlib.Path('stale.cfg').unlink(missing_ok=True)", "faithful"),
    # the replay finds nothing to remove and does not try: not shown to be repeated
    ("os.path.exists('stale.cfg') and os.remove('stale.cfg')", "not_compared"),
])
def test_a_removal_is_a_file_effect(
    box: dict[str, Path], removal: str, verdict: str
) -> None:
    (box["work"] / "stale.cfg").write_text("old")
    script = _script(box, f"import pathlib\n{removal}\nprint('done')\n")
    capsule = _capture(box, sys.executable, script)
    assert not (box["work"] / "stale.cfg").exists()
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == verdict, replay["fidelity"]
    assert result.exit_code == (0 if verdict == "faithful" else 4), result.output


# ── controls: a legitimate run with no model, tool or network call ───────────


REPLAYING = "os.environ.get('NOVAFABRIC_REPLAY_MODE')"


@pytest.mark.parametrize("output", [
    # the real output is a recorded file, which the replay never writes
    "open('report.txt', 'w').write('result')\n",
    # the real output is renamed into place: its target is recorded too
    "open('db.tmp', 'w').write('r'); os.rename('db.tmp', 'db.bin')\n",
])
def test_a_lock_file_made_and_removed_before_an_early_exit_is_not_faithful(
    box: dict[str, Path], output: str
) -> None:
    script = _script(box, (
        "import sys\n"
        "open('run.lock', 'w').close()\n"
        "os.remove('run.lock')\n"
        f"if {REPLAYING}:\n"
        "    sys.exit(0)\n" + output
    ))
    capsule = _capture(box, sys.executable, script)
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    _assert_not_compared(result, replay, "file_effects")
    assert _check(replay, "outcome_evidence")["equal"] is None


@pytest.mark.skipif(sys.platform == "win32", reason="needs /bin/sh")
def test_a_console_script_with_the_sh_trampoline_is_observed(box: dict[str, Path]) -> None:
    """What pip and uv write when the interpreter's path is too long for ``#!``."""
    script = box["work"] / "tool"
    script.write_text(
        "#!/bin/sh\n"
        f"""'''exec' "{sys.executable}" "$0" "$@"\n"""
        "' '''\n"
        f"{MARK}print('ok')\n"
    )
    script.chmod(0o755)
    capsule = _capture(box, str(script))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("body", [
    "print('answer: 42')\n",
    "open('out.txt', 'w').write('42')\n",
])
def test_a_compared_run_with_no_calls_stays_faithful(
    box: dict[str, Path], body: str
) -> None:
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "faithful", fidelity
    assert _check(replay, "observation")["equal"] is True
    assert _check(replay, "outcome_evidence")["equal"] is True
    assert replay["replay_contract"]["network_call_surface"] == "python-inet-connect"
    assert result.exit_code == 0, result.output
    assert "scope: the launched Python process" in result.output


def test_a_python_script_with_a_shebang_is_observed(box: dict[str, Path]) -> None:
    script = box["work"] / "tool"
    script.write_text(f"#!{sys.executable}\n{MARK}print('ok')\n")
    script.chmod(0o755)
    capsule = _capture(box, str(script))
    result, replay = _replay(box, capsule)
    assert _marks(box) == 1
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert result.exit_code == 0, result.output


# ── MCP tools/call below ClientSession.call_tool ─────────────────────────────

SERVER = '''
import json, sys

log = sys.argv[1]
for raw in sys.stdin:
    message = json.loads(raw)
    method = message.get("method")
    with open(log, "a") as fh:
        fh.write(str(method) + "\\n")
    if "id" not in message:
        continue
    params = message.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "s", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
    else:
        result = {"content": [{"type": "text", "text": "answer"}], "isError": False}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
'''

CLIENT = '''
import asyncio, sys
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

# one log per phase: a second run appending to the first one's log is not under test
phase = "replay" if os.environ.get("NOVAFABRIC_REPLAY_MODE") else "capture"


async def main():
    params = StdioServerParameters(command=sys.executable, args=[sys.argv[1], sys.argv[2] + phase])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        await session.list_tools()
        result = await session.call_tool("echo", {"text": "q1"})
        print(result.content[0].text)
        call = types.CallToolRequestParams(name="echo", arguments={"text": "extra"})
        try:
            await session.send_request(
                types.ClientRequest(types.CallToolRequest(params=call)), types.CallToolResult
            )
        except Exception:
            pass  # a workload that swallows the refusal must not turn faithful


asyncio.run(main())
'''


@pytest.mark.parametrize("args,refused", [((), True), (("--permissive",), True),
                                          (("--permissive", "--allow-unknown-mutation"), False)])
def test_an_mcp_call_sent_with_send_request_is_never_faithful(
    box: dict[str, Path], args: tuple[str, ...], refused: bool
) -> None:
    pytest.importorskip("mcp")
    server = box["work"] / "server.py"
    server.write_text(SERVER)
    log = box["marks"].parent / "server."
    capsule = _capture(box, sys.executable, _script(box, CLIENT), str(server), str(log))
    assert Path(f"{log}capture").read_text().split().count("tools/call") == 2
    records = (capsule / "tool-calls.jsonl").read_text().splitlines()
    assert len([line for line in records if json.loads(line)]) == 1  # send_request: no record

    result, replay = _replay(box, capsule, *args)

    assert _marks(box) == 1
    received = Path(f"{log}replay").read_text().split()
    assert received.count("initialize") == 1  # the server's log works in this phase
    assert received.count("tools/call") == (0 if refused else 1), received
    fidelity = replay["fidelity"]
    assert fidelity["verdict"] == "diverged", fidelity
    assert result.exit_code == 4, result.output
    contract = replay["replay_contract"]
    # Counted as call_tool counts it: strict raises on the divergence itself,
    # --permissive records the refusal after warning.
    assert contract["tool_calls_refused"] == (1 if refused and args else 0)
    assert replay["tool_calls_unmatched"] == 1
    assert contract["tool_calls_live_by_tool"] == (
        [] if refused else
        [{"surface": "mcp.ClientSession.call_tool", "tool_name": "echo", "count": 1}]
    )


# ── effects that looked compared and were not ────────────────────────────────

PHASE = 'import os, subprocess, sys\nREPLAY = bool(os.environ.get("NOVAFABRIC_REPLAY_MODE"))\n'

LOST_OR_DIFFERENT = {
    "a fork child writes a different report": """
import multiprocessing
def job():
    open('report.csv', 'w').write('999' if REPLAY else '100')
child = multiprocessing.get_context('fork').Process(target=job)
child.start(); child.join()
""",
    "a second output at a moved name is never made": """
open('part.csv', 'w').write('header'); os.replace('part.csv', 'part1.csv')
if not REPLAY:
    open('part.csv', 'w').write('100'); subprocess.run(['mv', 'part.csv', 'part.sent'], check=True)
""",
    "a fork child consumes a different second output": """
import multiprocessing
open('part.csv', 'w').write('header'); os.replace('part.csv', 'part1.csv')
open('part.csv', 'w').write('999' if REPLAY else '100')
def consume():
    open('part.sent', 'w').write(open('part.csv').read()); os.remove('part.csv')
child = multiprocessing.get_context('fork').Process(target=consume)
child.start(); child.join()
""",
    "a moved name is filled again by a rename and then taken away": """
open('part.csv', 'w').write('header'); os.replace('part.csv', 'part1.csv')
if not REPLAY:
    open('next.csv', 'w').write('100'); os.replace('next.csv', 'part.csv')
    subprocess.run(['mv', 'part.csv', 'part.sent'], check=True)
""",
    "a rename that failed is not a move": """
os.mkdir('archive') if not os.path.isdir('archive') else None
if not REPLAY:
    open('out.csv', 'w').write('100')
    try:
        os.rename('out.csv', 'archive')
    except OSError:
        subprocess.run(['mv', 'out.csv', 'archive/out.csv'], check=True)
""",
    "a report written through /proc/self/cwd": """
if not REPLAY:
    open('/proc/self/cwd/report.csv', 'w').write('100')
""",
    "a report written through the bytecode cache writer": """
from importlib.machinery import SourceFileLoader
if not REPLAY:
    SourceFileLoader('agent', sys.argv[0])._cache_bytecode(sys.argv[0], 'report.csv', b'100')
""",
    "a leftover the replay only opens and changes the mode of": """
if REPLAY:
    open('out.csv', 'a').close()
else:
    open('out.csv', 'w').write('100')
os.chmod('out.csv', 0o644)
""",
}


@pytest.mark.skipif(sys.platform != "linux", reason="fork, /proc and mv")
@pytest.mark.parametrize("case", sorted(LOST_OR_DIFFERENT))
def test_a_lost_or_different_output_is_never_passed(box: dict[str, Path], case: str) -> None:
    body = PHASE + LOST_OR_DIFFERENT[case] + "print('done')\n"
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    assert _marks(box) >= 1
    _assert_not_compared(result, replay, "file_effects")


def test_the_same_target_written_atomically_twice_stays_faithful(box: dict[str, Path]) -> None:
    body = """import os
for value in ('1', '2'):
    open('state.tmp', 'w').write(value)
    os.replace('state.tmp', 'state.json')
print('done')
"""
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert result.exit_code == 0, result.output


@pytest.mark.skipif(sys.platform == "win32", reason="needs sh")
def test_a_program_only_the_replay_starts_leaves_the_files_not_compared(
    box: dict[str, Path],
) -> None:
    """The capture started nothing, so only the replayed process itself can say that a
    program it started may have written files."""
    body = PHASE + """open('report.csv', 'w').write('100')
if REPLAY:
    subprocess.run(['sh', '-c', 'echo 100 > extra.csv'], check=True)
print('done')
"""
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    assert (box["work"] / "extra.csv").exists()
    check = _check(replay, "file_effects")
    assert check["equal"] is None, replay["fidelity"]
    assert "started a program" in check["note"]
    assert result.exit_code == 4, result.output


STILL_FAITHFUL = {
    "a python child with the usual environment and one more variable": """
subprocess.run([sys.executable, '-c', "open('out.csv', 'w').write('100')"],
               env={**os.environ, 'EXTRA': '1'}, check=True)
""",
    "a copy that keeps the source's times over a leftover": """
import shutil
shutil.copy2(sys.argv[0], 'backup.csv')
""",
    "a child writes and the parent moves it into place": """
subprocess.run([sys.executable, '-c', "open('out.tmp', 'w').write('100')"], check=True)
os.replace('out.tmp', 'out.csv')
""",
}


@pytest.mark.parametrize("case", sorted(STILL_FAITHFUL))
def test_a_repeated_output_stays_faithful(box: dict[str, Path], case: str) -> None:
    body = PHASE + STILL_FAITHFUL[case] + "print('done')\n"
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert result.exit_code == 0, result.output


_SYSTEM_PROBES = pytest.mark.skipif(
    not (Path("/usr/bin/uname").is_file() or Path("/bin/uname").is_file()),
    reason="needs the system uname",
)
_LOADER_VARS = ("LD_", "DYLD_", "MALLOC", "Malloc", "GLIBC_", "GCONV_")


@pytest.fixture
def probe_box(box: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """The workload runs in an environment the probe rule can accept, and imports the
    code under test (not whatever copy is installed)."""
    for name in [k for k in os.environ if k.startswith(_LOADER_VARS)]:
        monkeypatch.delenv(name)
    src = str(Path(__file__).resolve().parents[2] / "src")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")])))
    return box


def _workload(
    box: dict[str, Path], when: str, spawn: str, *, spoof: bool = False
) -> tuple[Any, dict[str, Any]]:
    """Capture, then replay, a workload that runs *spawn* in the phase(s) *when*
    (``capture``, ``replay`` or ``both``) and writes ``report.csv`` in both."""
    prepare = (
        "open('uname', 'w').write('#!/bin/sh\\necho 100 > hidden.txt\\n')\n"
        "os.chmod('uname', 0o755)\n"
    ) if spoof else ""
    guard = {"capture": "not REPLAY", "replay": "REPLAY", "both": "True"}[when]
    body = (
        PHASE + prepare + f"if {guard}:\n"
        + "".join(f"    {line}\n" for line in spawn.strip().split("\n"))
        + "open('report.csv', 'w').write('100')\nprint('done')\n"
    )
    capsule = _capture(box, sys.executable, _script(box, body))
    return _replay(box, capsule)


@_SYSTEM_PROBES
@pytest.mark.parametrize("spawn", [
    # what platform.platform() runs, once per process, while building request headers
    "import platform\nplatform.platform()",
    "subprocess.run(['uname', '-a'], check=False, capture_output=True)",
    "subprocess.run(['/usr/bin/uname', '-m'], check=False, capture_output=True)",
])
@pytest.mark.parametrize("when", ["capture", "both"])
def test_a_read_only_system_probe_does_not_hide_the_comparison(
    probe_box: dict[str, Path], spawn: str, when: str
) -> None:
    """In the capture only (the replay serves the SDK's responses and builds no request),
    or in both phases: the replay observer exempts the same probe."""
    result, replay = _workload(probe_box, when, spawn)
    assert replay["fidelity"]["verdict"] == "faithful", replay["fidelity"]
    assert _check(replay, "file_effects")["equal"] is True
    assert result.exit_code == 0, result.output
    if when == "both":
        contract = replay["replay_contract"]
        assert contract["child_processes_read_only_probes"] >= 1
        assert contract["child_processes_unobserved"] == 0
        assert "uname" in contract["child_processes_argv0"]


@_SYSTEM_PROBES
def test_a_probe_in_both_phases_is_not_called_faithful_when_the_replay_runs_another_program(
    probe_box: dict[str, Path],
) -> None:
    spawn = "subprocess.run(['uname', '-p'], check=False, capture_output=True)\n" + (
        "if REPLAY:\n    subprocess.run(['sh', '-c', 'true'], check=False)"
    )
    result, replay = _workload(probe_box, "both", spawn)
    assert replay["fidelity"]["verdict"] != "faithful", replay["fidelity"]
    assert result.exit_code == 4, result.output


@pytest.mark.skipif(sys.platform == "win32", reason="needs sh")
@pytest.mark.parametrize("spawn,spoof", [
    # a program of the same name earlier on PATH is not the system's
    ("subprocess.run(['uname', '-p'], check=False, capture_output=True, "
     "env={**os.environ, 'PATH': os.getcwd() + os.pathsep + os.environ['PATH']})", True),
    # a relative PATH entry is the child's working directory
    ("subprocess.run(['uname', '-p'], check=False, capture_output=True, "
     "env={**os.environ, 'PATH': '.' + os.pathsep + os.environ['PATH']})", True),
    ("subprocess.run(['./uname', '-p'], check=False, capture_output=True)", True),
    # a flag outside the listed ones, an operand, a long option, a shell
    ("subprocess.run(['uname', '--version'], check=False, capture_output=True)", False),
    ("subprocess.run(['uname', '-p', 'report.csv'], check=False, capture_output=True)", False),
    ("subprocess.run(['sh', '-c', 'uname -p > hidden.txt'], check=False)", False),
])
def test_a_probe_name_does_not_make_an_unobserved_program_observed(
    probe_box: dict[str, Path], spawn: str, spoof: bool
) -> None:
    result, replay = _workload(probe_box, "capture", spawn, spoof=spoof)
    _assert_not_compared(result, replay, "file_effects")


@_SYSTEM_PROBES
@pytest.mark.skipif(not hasattr(os, "POSIX_SPAWN_OPEN"), reason="needs posix_spawn file actions")
@pytest.mark.parametrize("spawn", [
    # the open happens in libc: no audit event, so os.posix_spawn is never a probe
    "pid = os.posix_spawn('/usr/bin/uname', ['uname', '-p'], os.environ, file_actions=["
    "(os.POSIX_SPAWN_OPEN, 1, 'hidden.txt', os.O_WRONLY | os.O_CREAT, 0o644)])\n"
    "os.waitpid(pid, 0)",
    "os.waitpid(os.posix_spawn('/usr/bin/uname', ['uname', '-p'], os.environ, file_actions=["
    "(os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0)]), 0)",
])
def test_os_posix_spawn_is_never_a_probe(probe_box: dict[str, Path], spawn: str) -> None:
    result, replay = _workload(probe_box, "capture", spawn)
    _assert_not_compared(result, replay, "file_effects")


@_SYSTEM_PROBES
@pytest.mark.parametrize("spawn", [
    # no PATH search: runs ./uname
    "os.waitpid(os.posix_spawn('uname', ['uname', '-p'], {'PATH': '/usr/bin'}), 0)",
    # searches the parent's PATH, not the env given to the child
    "os.environ['PATH'] = os.getcwd() + os.pathsep + os.environ['PATH']\n"
    "os.waitpid(os.posix_spawnp('uname', ['uname', '-p'], {'PATH': '/usr/bin'}), 0)",
])
def test_posix_spawn_resolves_the_program_in_another_way_than_the_rule(
    probe_box: dict[str, Path], spawn: str
) -> None:
    result, replay = _workload(probe_box, "capture", spawn, spoof=True)
    _assert_not_compared(result, replay, "file_effects")


@_SYSTEM_PROBES
@pytest.mark.skipif(sys.platform != "linux", reason="the GNU loader's debug output")
@pytest.mark.parametrize("spawn", [
    # in the env given to the child
    "subprocess.run(['uname', '-p'], check=False, capture_output=True, env={'PATH': "
    "'/usr/bin:/bin', 'LD_DEBUG': 'libs', 'LD_DEBUG_OUTPUT': 'hidden_ld'})",
    # in the environment the child inherits: os.putenv does not change os.environ
    # (set around the probe only: every other child of the workload would inherit them)
    "os.putenv('LD_DEBUG', 'libs')\nos.putenv('LD_DEBUG_OUTPUT', 'hidden_ld')\n"
    "subprocess.run(['uname', '-p'], check=False, capture_output=True)\n"
    "os.unsetenv('LD_DEBUG')\nos.unsetenv('LD_DEBUG_OUTPUT')",
])
def test_a_loader_variable_makes_the_probe_unobserved(
    probe_box: dict[str, Path], spawn: str
) -> None:
    """``LD_DEBUG_OUTPUT`` makes the dynamic loader write a file from inside ``uname``."""
    result, replay = _workload(probe_box, "capture", spawn)
    fidelity = replay["fidelity"]
    differing = [(c["name"], c.get("note")) for c in fidelity["checks"] if c.get("equal") is False]
    assert result.exit_code == 4, (result.output, differing)
    assert _check(replay, "file_effects")["equal"] is None, (differing, fidelity)
    assert list(probe_box["work"].glob("hidden_ld*"))  # the loader did write it


@pytest.mark.skipif(sys.platform == "win32", reason="needs sh")
@pytest.mark.parametrize("child", [
    "['sh', '-c', 'echo 100 > report.csv']",
    "[sys.executable, '-I', '-S', '-c', \"open('report.csv', 'w').write('100')\"]",
    "[sys.executable, '-c', \"open('report.csv', 'w').write('100')\"], "
    "env={**os.environ, 'PYTHONPATH': '/nonexistent'}",
    "['./child.py']",
])
def test_an_output_of_an_unobserved_child_is_never_passed(
    box: dict[str, Path], child: str
) -> None:
    prepare = (
        "open('child.py', 'w').write(\"#!/usr/bin/env -S python3 -I\\nopen('report.csv','w')\\n\")\n"
        "os.chmod('child.py', 0o755)\n"
    )
    body = PHASE + prepare + f"if not REPLAY:\n    subprocess.run({child}, check=True)\nprint('done')\n"
    capsule = _capture(box, sys.executable, _script(box, body))
    result, replay = _replay(box, capsule)
    _assert_not_compared(result, replay, "file_effects")
