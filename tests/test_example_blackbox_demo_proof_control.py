"""Shell safety-contract tests using a fake `nova` CLI, not real capture.

These checks exercise whether the demo propagates failing command status and
labels proof honestly. Actual NovaSeal cryptography and real capsule capture
remain covered only by NovaFabric's full installed-wheel tests.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1] / "examples" / "blackbox_demo"
SCRIPT = DEMO / "run_demo.sh"

FAKE_NOVA = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
command = args.pop(0)
with open(os.environ["FAKE_CALL_LOG"], "a", encoding="utf-8") as out:
    out.write(command + " " + " ".join(args) + "\n")
if command == "capture":
    mode = args[args.index("--mode") + 1]
    base = Path(args[args.index("--output-dir") + 1])
    run_id = ("01ARZ3NDEKTSV4RRFFQ69G5FAV" if mode == "bad" else
              "01ARZ3NDEKTSV4RRFFQ69G5FAW")
    capsule = base / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: " + run_id + "\n")
    (capsule / "model-calls.jsonl").write_text("{}\n")
    if os.environ.get("FAKE_SEALED") in ("both", mode):
        (capsule / ".seal").mkdir()
        (capsule / ".seal" / "manifest.dsse").write_text("fake-test-marker")
    Path("outputs").mkdir(exist_ok=True)
    (Path("outputs") / "decision.json").write_text(json.dumps({"mode": mode}))
    print("fake capture completed (run_id=" + run_id + ")")
    if os.environ.get("FAKE_CAPTURE_FAILURE") == mode:
        sys.exit(9)
elif command == "verify":
    print("fake verifier, not a cryptographic check")
    if os.environ.get("FAKE_VERIFY_FAILURE") in ("both", Path(args[0]).name):
        sys.exit(8)
elif command in ("validate", "scan-secrets", "replay", "diff", "lineage"):
    print("fake " + command + " OK")
else:
    sys.exit(4)
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(tmp_path: Path, **options: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    cli = tmp_path / "fake_nova"
    cli.write_text(FAKE_NOVA, encoding="utf-8")
    cli.chmod(0o755)
    log = tmp_path / "calls.txt"
    log.touch()
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "NOVAFABRIC_HOME": str(home / "novafabric"),
        "NOVA": str(cli),
        "PYTHON": sys.executable,
        "DEMO_PORT": str(_free_port()),
        "FAKE_CALL_LOG": str(log),
        **options,
    }
    proc = subprocess.Popen(
        ["sh", str(SCRIPT)],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=12)
    except subprocess.TimeoutExpired:
        # A dead shell may leave a background mock holding capture pipes open.
        os.killpg(proc.pid, signal.SIGKILL)
        stdout, stderr = proc.communicate(timeout=3)
        pytest.fail(f"demo shell hung: stdout={stdout[-300:]}, stderr={stderr[-300:]}")
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr), log.read_text(
        encoding="utf-8"
    ).splitlines()


def test_no_seal_reports_not_evaluated_without_failing_task(tmp_path: Path) -> None:
    result, calls = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DEMO COMPLETE" in result.stdout
    assert "PROOF:     NOT_EVALUATED" in result.stdout
    assert not any(c.startswith("verify ") for c in calls)


def test_explicit_required_proof_refuses_unsealed_capsules(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, REQUIRE_VERIFIED="1")
    assert result.returncode != 0
    assert "REQUIRE_VERIFIED=1" in result.stderr
    assert "DEMO COMPLETE" not in result.stdout


def test_two_sealed_capsules_require_two_successful_checks(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, FAKE_SEALED="both", REQUIRE_VERIFIED="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PROOF:     CHECKS_PASSED" in result.stdout
    assert sum(c.startswith("verify ") for c in calls) == 2


def test_failed_verification_cannot_end_as_success(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, FAKE_SEALED="both", FAKE_VERIFY_FAILURE="both")
    assert result.returncode != 0
    assert "verification failed" in result.stderr
    assert "DEMO COMPLETE" not in result.stdout


@pytest.mark.parametrize("mode", ["bad", "fixed"])
def test_failed_capture_exit_cannot_be_masked_by_a_pipe(tmp_path: Path, mode: str) -> None:
    result, calls = _run(tmp_path, FAKE_CAPTURE_FAILURE=mode)
    assert result.returncode != 0
    assert f"{mode}-run capture failed" in result.stderr
    assert "DEMO COMPLETE" not in result.stdout
    assert not any(c.startswith("verify ") for c in calls)


def test_explicit_skip_never_claims_checked_proof(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, FAKE_SEALED="both", SKIP_VERIFY="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PROOF:     NOT_EVALUATED" in result.stdout
    assert not any(c.startswith("verify ") for c in calls)
