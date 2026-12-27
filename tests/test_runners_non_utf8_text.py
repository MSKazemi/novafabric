"""The runners take a command, path or directory name that is not UTF-8.

Python holds such a byte as a lone surrogate (``surrogateescape``), which a strict
``.encode()`` refuses. A job script carries the original byte, so the job runs what was
asked and the LSF report is masked against what it quotes. A note NovaFabric adds to a
log, and the job script copy kept in the capsule, escape it and stay UTF-8: a file that
is not UTF-8 is scanned as a binary, by fewer masking rules.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.runners import DockerRunner, LocalRunner, LSFRunner, PBSRunner, RunnerJobSpec
from novafabric.runners._image import ImageInspection
from novafabric.runners._poll import read_finished_logs, read_log_pair

#: The byte 0xFF, as ``surrogateescape`` reads it from argv, the environment or a path.
BAD = "\udcff"
PASSWORD = "hunter2" + BAD + "-pw"
SETTING = "it's-" + BAD + "-s3cr3t"
COMMAND = ["python", f"agent{BAD}.py", "--password", PASSWORD]


def _spec(capsule: Path, command: list[str], **options: object) -> RunnerJobSpec:
    capsule.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTNONUTF80000000000000", command=command,
        capsule_dir=capsule, env={"PATH": "/usr/bin"}, timeout_s=5.0,
        runner_options={"poll_interval_s": 0.01, **options},
    )


def _batch(
    runner: LSFRunner | PBSRunner, spec: RunnerJobSpec,
    submit: Callable[[bytes], bytes], state: bytes,
) -> tuple[bytes, Any]:
    """Run *spec* against a fake scheduler; the script it was given, and the result."""
    seen: list[bytes] = []

    def fake(argv: list[str], *_a: Any, **k: Any) -> subprocess.CompletedProcess[bytes]:
        if Path(str(argv[0])).name in ("bsub", "qsub"):
            seen.append(k["input"])
            return subprocess.CompletedProcess(argv, 0, submit(k["input"]), b"")
        return subprocess.CompletedProcess(argv, 0, state, b"")

    with patch("subprocess.run", side_effect=fake), patch("time.sleep"):
        result = runner.run(spec)
    return seen[0], result


def test_lsf_submits_the_original_bytes_and_masks_them_in_the_job_report(
    tmp_path: Path,
) -> None:
    spec = _spec(tmp_path / "cap", COMMAND, extra_env={"SETTING": SETTING})
    log = spec.capsule_dir / "stdout.7.log"

    def bsub(script: bytes) -> bytes:  # LSF's report quotes the script
        log.write_bytes(
            b"ran\n# LSBATCH: User input\n" + script
            + b"The output (if any) is above this job summary.\n"
        )
        return b"Job <7> is submitted.\n"

    script, result = _batch(LSFRunner(), spec, bsub, b"7 u DONE q h h j Oct 24\n")

    assert b"agent\xff.py" in script
    assert b"hunter2\xff-pw" in script
    assert result.runner_status == "completed", result.runner_error
    for text in (result.stdout, log.read_bytes()):
        assert text.startswith(b"ran\n")
        assert b"export SETTING=***" in text
        assert b"s3cr3t" not in text
        assert b"hunter2" not in text
    assert "job_report_unmasked" not in result.runner_metadata


def test_pbs_submits_the_original_bytes_and_keeps_an_escaped_masked_copy(
    tmp_path: Path,
) -> None:
    spec = _spec(tmp_path / "cap", COMMAND)

    script, result = _batch(
        PBSRunner(), spec, lambda _script: b"8.server\n", b"job_state = F\nExit_status = 0\n"
    )

    assert b"agent\xff.py" in script
    assert b"hunter2\xff-pw" in script
    assert result.runner_status == "completed", result.runner_error
    (kept,) = spec.capsule_dir.glob("nova-*.pbs")
    text = kept.read_text(encoding="utf-8")  # still UTF-8, so scanned as text
    assert "agent\\udcff.py" in text
    assert "hunter2" not in text


def test_a_missing_job_log_under_such_a_name_is_named(tmp_path: Path) -> None:
    logs = tmp_path / f"logs{BAD}"
    metadata: dict[str, Any] = {}

    _, stderr = read_finished_logs(
        logs / "out", logs / "err", poll_interval=0, metadata=metadata
    )

    assert "job log not found" in stderr.decode()
    assert "logs\\udcff/out" in stderr.decode()
    assert metadata["output_capture"] == "incomplete"


@pytest.mark.skipif(sys.platform == "darwin", reason="the filesystem refuses the name")
def test_an_unreadable_job_log_under_such_a_name_is_named(tmp_path: Path) -> None:
    log = tmp_path / f"out{BAD}"
    log.mkdir()

    _, stderr = read_log_pair(log, tmp_path / "err", metadata={})

    assert "out\\udcff (it is not a regular file)" in stderr.decode()


def test_a_local_command_of_such_a_name_that_is_not_found_is_reported(
    tmp_path: Path,
) -> None:
    result = LocalRunner().run(_spec(tmp_path, [f"nova-no-such-command{BAD}"]))

    assert (result.exit_code, result.runner_status) == (127, "failed_setup")
    assert result.stderr == b"command not found: nova-no-such-command\\udcff"


def test_a_local_launch_error_holding_such_text_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise RuntimeError(f"bad {BAD}")

    monkeypatch.setattr(subprocess, "Popen", refuse)

    result = LocalRunner().run(_spec(tmp_path, ["true"]))

    assert result.stderr == b"bad \\udcff"


@pytest.mark.parametrize("error", [FileNotFoundError, RuntimeError])
def test_a_docker_launch_error_holding_such_text_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise error(f"bad {BAD}")

    monkeypatch.setattr("novafabric.runners._docker._run_bounded", refuse)
    monkeypatch.setattr(
        DockerRunner, "_inspect_image", lambda *_a: ImageInspection(error="not read")
    )

    result = DockerRunner().run(_spec(tmp_path, ["true"], image="img"))

    assert result.runner_status == "failed_setup"
    assert result.stderr == b"bad \\udcff"
