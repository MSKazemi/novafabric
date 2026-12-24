"""Regression tests for examples/blackbox_demo.

The demo's step 1 used to grep ``.novafabric/runs/<id>`` out of ``nova
capture`` output, a path the CLI stopped writing long ago — every run died with
"Could not parse capsule path". These tests drive the demo's parsing against
*real* ``nova capture`` output (in a temporary NOVAFABRIC_HOME, never the
user's), and run the whole demo end to end, so the script cannot drift from the
CLI again.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

DEMO_DIR = Path(__file__).resolve().parent.parent / "examples" / "blackbox_demo"
HELPER = DEMO_DIR / "capsule_path.sh"
SCRIPT = DEMO_DIR / "run_demo.sh"
README = DEMO_DIR / "README.md"
BIN_DIR = Path(sys.executable).parent
NOVA = BIN_DIR / "nova"

pytestmark = pytest.mark.skipif(
    shutil.which("sh") is None or not NOVA.is_file(),
    reason="needs a POSIX sh and the installed nova console script",
)


def _isolated_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("NOVAFABRIC_") and k not in {"FORCE_COLOR", "COLORTERM"}
    }
    env["NOVAFABRIC_HOME"] = str(tmp_path / "home")
    env["NOVAFABRIC_SUGGEST"] = "0"
    env["PATH"] = f"{BIN_DIR}:{env.get('PATH', '')}"
    env.update(extra)
    return env


def _capsule_path(base: Path, output: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", '. "$0"; capsule_path "$1" "$2"', str(HELPER), str(base), output],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _real_capture(tmp_path: Path, base: Path, columns: str) -> str:
    result = subprocess.run(
        [str(NOVA), "capture", "--output-dir", str(base), "--", sys.executable, "-c", "print(1)"],
        capture_output=True,
        text=True,
        env=_isolated_env(tmp_path, COLUMNS=columns),
        cwd=tmp_path,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_capsule_path_resolves_real_capture_output(tmp_path: Path) -> None:
    """At 40 columns the console breaks the printed path across lines; the
    run-id token survives, so the helper still finds the exact directory.
    (The default width is covered by test_demo_runs_end_to_end.)"""
    base = tmp_path / "a deep capsule base directory" / "with spaces"
    output = _real_capture(tmp_path, base, columns="40")

    result = _capsule_path(base, output)

    assert result.returncode == 0, result.stderr
    capsule = Path(result.stdout.strip())
    assert capsule.parent == base
    assert (capsule / "capsule.yaml").is_file()
    assert (capsule / "model-calls.jsonl").is_file()


def test_capsule_path_fails_when_output_has_no_run_id(tmp_path: Path) -> None:
    result = _capsule_path(tmp_path, "✗ Cannot start capture: something broke")
    assert result.returncode == 1
    assert result.stdout == ""


def test_capsule_path_fails_when_the_directory_does_not_exist(tmp_path: Path) -> None:
    result = _capsule_path(tmp_path, "✓ Capsule written: x  (run_id=01M4FCCTZX5M9K118VDKR9ZD17)")
    assert result.returncode == 1
    assert result.stdout == ""


def test_no_demo_surface_names_the_retired_runs_path() -> None:
    for path in (SCRIPT, README):
        assert ".novafabric/runs" not in path.read_text(encoding="utf-8"), path


def test_demo_runs_end_to_end(tmp_path: Path) -> None:
    pytest.importorskip("openai")
    env = _isolated_env(
        tmp_path,
        NOVA=str(NOVA),
        PYTHON=sys.executable,
        SKIP_VERIFY="1",
    )
    result = subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=300,
    )
    log = result.stdout + result.stderr
    assert result.returncode == 0, log
    assert "DEMO COMPLETE" in result.stdout
    capsules = sorted((tmp_path / "home" / "capsules").iterdir())
    assert len(capsules) == 2, capsules
    for capsule in capsules:
        assert f"{capsule}" in result.stdout


@pytest.mark.parametrize("level", ["minimal", "standard", "forensic"])
def test_model_calls_hold_the_request_messages_and_response_at_every_level(
    tmp_path: Path, level: str
) -> None:
    """Pins today's default: SDK model-call capture keeps the prompt and the reply at any level.

    AGENTS.md and docs/architecture.md (invariant 4) say this invariant is not met because of
    exactly this. If a level now keeps content out of ``model-calls.jsonl``, update both texts,
    ``LEVEL_EFFECTS`` in ``policies/capture_level.py`` and the capture-level docs in the same
    change; ``tests/docs/test_capture_level_claims.py`` fails until you do.
    """
    import json

    pytest.importorskip("openai")
    env = _isolated_env(
        tmp_path,
        NOVA=str(NOVA),
        PYTHON=sys.executable,
        SKIP_VERIFY="1",
        NOVA_CAPTURE_LEVEL=level,
    )
    # Control: the level really reaches a process started with this environment, so a pass
    # below cannot be a run where NOVA_CAPTURE_LEVEL was silently ignored. Only the payload
    # level differs here; the demo makes no tool calls, so the capsule cannot show it.
    control = subprocess.run(
        [
            sys.executable,
            "-c",
            "from novafabric.capture.record import _payloads_enabled; print(_payloads_enabled())",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert control.stdout.strip() == str(level == "forensic"), control.stdout + control.stderr
    result = subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    capsules = sorted((tmp_path / "home" / "capsules").iterdir())
    assert capsules, "the demo wrote no capsule"
    for capsule in capsules:
        records = [
            json.loads(line)
            for line in (capsule / "model-calls.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert records, f"{capsule.name}: no model call recorded"
        for record in records:
            assert record.get("gen_ai.request.messages"), f"{level}: request messages missing"
            assert record.get("gen_ai.response.choices"), f"{level}: response choices missing"


FAIL_CLOSED_MESSAGES = {
    "capture_bad": "ERROR: bad-run capture failed",
    "capture_fixed": "ERROR: fixed-run capture failed",
    "verify": "ERROR: bad-run verification failed",
    "verify_fixed": "ERROR: fixed-run verification failed",
}


@pytest.mark.parametrize("failure", sorted(FAIL_CLOSED_MESSAGES))
def test_demo_fails_closed_when_command_fails(tmp_path: Path, failure: str) -> None:
    """A printed run ID must not hide a failed capture or seal verification."""
    fake_nova = tmp_path / "fake-nova"
    fake_nova.write_text(
        f"#!{sys.executable}\n"
        "import os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "failure = os.environ['DEMO_TEST_FAILURE']\n"
        "if args[0] == 'capture':\n"
        "    mode = args[-1]\n"
        "    base = pathlib.Path(args[args.index('--output-dir') + 1])\n"
        "    run_id = '01M4FCCTZX5M9K118VDKR9ZD17' if mode == 'bad' else "
        "'01M4FCCTZX5M9K118VDKR9ZD18'\n"
        "    capsule = base / run_id\n"
        "    capsule.mkdir(parents=True, exist_ok=True)\n"
        "    (capsule / 'model-calls.jsonl').write_text('{}\\n')\n"
        "    (capsule / '.seal').mkdir(exist_ok=True)\n"
        "    (capsule / '.seal' / 'manifest.dsse').write_text('test-marker')\n"
        "    pathlib.Path('outputs').mkdir(exist_ok=True)\n"
        "    pathlib.Path('outputs/decision.json').write_text('{}')\n"
        "    print('run_id=' + run_id)\n"
        "    sys.exit(7 if failure == 'capture_' + mode else 0)\n"
        "if args[0] == 'verify' and failure == 'verify' and args[1].endswith('D17'):\n"
        "    sys.exit(1)\n"
        "if args[0] == 'verify' and failure == 'verify_fixed' and args[1].endswith('D18'):\n"
        "    sys.exit(1)\n",
        encoding="utf-8",
    )
    fake_nova.chmod(0o700)
    env = _isolated_env(
        tmp_path,
        NOVA=str(fake_nova),
        PYTHON=sys.executable,
        SKIP_VERIFY="0",
        DEMO_TEST_FAILURE=failure,
    )
    result = subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=30,
    )
    assert result.returncode != 0
    assert "DEMO COMPLETE" not in result.stdout
    assert FAIL_CLOSED_MESSAGES[failure] in result.stderr, result.stderr


def test_demo_does_not_use_an_unrelated_listener(tmp_path: Path) -> None:
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        env = _isolated_env(
            tmp_path,
            NOVA="/nonexistent-nova",
            PYTHON=sys.executable,
            DEMO_PORT=str(occupied.getsockname()[1]),
            SKIP_VERIFY="1",
        )
        result = subprocess.run(
            ["sh", str(SCRIPT)],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            timeout=30,
        )
    assert result.returncode != 0
    assert "mock LLM server exited during startup" in result.stderr
    assert "STEP 1" not in result.stdout


def test_agent_writes_no_decision_when_the_model_reply_is_invalid(tmp_path: Path) -> None:
    """The decision is validated before anything lands in outputs/, not only in a unit test."""
    import http.server
    import json
    import threading

    pytest.importorskip("openai")
    reply = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "novafabric-mock-v1",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": '{"action": "rm -rf /"}'},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    body = json.dumps(reply).encode()

    class Stub(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = _isolated_env(
            tmp_path, OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_address[1]}/v1"
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT.parent / "agent.py"), "--mode", "bad"],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "invalid decision" in result.stderr
    assert "rm -rf" not in result.stdout + result.stderr
    assert not (tmp_path / "outputs" / "decision.json").exists()


def test_demo_without_openai_says_what_to_install(tmp_path: Path) -> None:
    """The agent's ImportError is only in the capsule; the script printed no reason."""
    fake_nova = tmp_path / "fake-nova"
    fake_nova.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_nova.chmod(0o700)
    python = tmp_path / "python-without-openai"
    python.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = -c ]; then echo \"No module named 'openai'\" >&2; exit 1; fi\n"
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o700)
    result = subprocess.run(
        ["sh", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=_isolated_env(tmp_path, NOVA=str(fake_nova), PYTHON=str(python), SKIP_VERIFY="1"),
        cwd=tmp_path,
        timeout=30,
    )
    assert result.returncode == 1
    assert "bad-run capture failed" in result.stderr
    assert f"{python} -m pip install openai" in result.stderr
