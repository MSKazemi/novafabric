"""Unit tests for the DockerRunner (ADR-0025 Runners.2).

These tests mock subprocess.run so they pass on any machine — no docker
daemon required. End-to-end testing against a real docker daemon is
out of scope here (would require an image and a running daemon in CI).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from _docker_container_env import container_env

from novafabric.runners import (
    ContainerEvalError,
    DockerRunner,
    RunnerJobSpec,
    RunnerSpec,
    _docker,
    _local,
)

# Bound at import, so these tests use the real function, not the conftest route.
from novafabric.runners._docker import _coerce_str_dict, _coerce_str_list, _run_bounded
from novafabric.runners._types import interrupted_result


def _spec(
    tmp_path: Path, command: list[str], **kwargs: object
) -> RunnerJobSpec:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTDOCKER0000000000000000",
        command=command,
        capsule_dir=capsule_dir,
        env={
            "NOVAFABRIC_CAPSULE_DIR": str(capsule_dir),
            "NOVAFABRIC_SPAN_ID": "0" * 16,
            "PATH": "/usr/bin",
        },
        **kwargs,  # type: ignore[arg-type]
    )


class TestDockerRunnerProtocol:
    def test_satisfies_runner_spec(self) -> None:
        runner: RunnerSpec = DockerRunner()
        assert runner.name == "docker"
        assert "docker" in runner.description.lower()


class TestDockerRunnerSupports:
    def test_returns_false_when_binary_not_on_path(self) -> None:
        with patch("shutil.which", return_value=None):
            ok, why = DockerRunner().supports()
        assert ok is False
        assert "not found" in why

    def test_returns_false_when_daemon_not_reachable(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["docker", "info"], returncode=1,
            stdout=b"", stderr=b"Cannot connect to the Docker daemon\n",
        )
        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", return_value=completed):
            ok, why = DockerRunner().supports()
        assert ok is False
        assert "not reachable" in why or "Cannot connect" in why

    def test_returns_true_when_daemon_responds(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["docker", "info"], returncode=0,
            stdout=b"24.0.7\n", stderr=b"",
        )
        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", return_value=completed):
            ok, why = DockerRunner().supports()
        assert ok is True
        assert why == ""


class TestDockerRunnerArgvConstruction:
    """The runner builds a `docker run` argv from the spec. We assert
    the argv has the expected shape — image, env, volumes, command —
    by capturing what subprocess.run is called with."""

    def _run_with_recorded_argv(
        self, spec: RunnerJobSpec
    ) -> list[str]:
        """Return the argv that DockerRunner would have invoked."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"", stderr=b"",
        )
        captured: list[list[str]] = []

        def _record(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            captured.append(argv)
            if argv[1:2] == ["run"]:
                self._client_env = kwargs.get("env")  # type: ignore[assignment]
            return completed

        with patch("subprocess.run", side_effect=_record):
            DockerRunner().run(spec)
        # One `docker run`, bracketed by `docker image inspect` before and after
        # it (ADR-0307: the capsule records the digest the runtime resolved).
        runs = [argv for argv in captured if argv[1:2] == ["run"]]
        inspects = [argv for argv in captured if argv[1:3] == ["image", "inspect"]]
        assert len(runs) == 1, f"expected 1 docker run, got {captured}"
        assert len(inspects) == 2 and len(captured) == 3, captured
        assert captured.index(runs[0]) == 1, "inspect, run, inspect — in that order"
        return runs[0]

    def _container_env(self, spec: RunnerJobSpec) -> dict[str, str]:
        """What the container receives: ``-e NAME`` resolved against the docker
        client's environment, ``-e NAME=VALUE`` literally (as docker does)."""
        self._client_env: dict[str, str] | None = None
        argv = self._run_with_recorded_argv(spec)
        return container_env(argv, self._client_env)

    def test_includes_run_rm_image_and_command(self, tmp_path: Path) -> None:
        argv = self._run_with_recorded_argv(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "myorg/agent:abc"},
        ))
        assert argv[0] == "docker"
        assert argv[1:3] == ["run", "--rm"]
        # Image appears before the command, command at the end.
        image_idx = argv.index("myorg/agent:abc")
        assert argv[image_idx + 1:] == ["python", "agent.py"]

    def test_passes_novafabric_env_into_container(self, tmp_path: Path) -> None:
        env = self._container_env(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x"},
        ))
        # NOVAFABRIC_CAPSULE_DIR is rewritten to the in-container path,
        # not the host path. NOVAFABRIC_SPAN_ID is passed through.
        assert env["NOVAFABRIC_CAPSULE_DIR"] == "/novafabric/capsule", env
        assert env["NOVAFABRIC_SPAN_ID"] == "0" * 16

    def test_does_not_leak_arbitrary_host_env(self, tmp_path: Path) -> None:
        """PATH and other host env vars must NOT be auto-forwarded to the
        container — only NOVAFABRIC_* and explicit extra_env."""
        env = self._container_env(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x"},
        ))
        assert "PATH" not in env, f"PATH leaked into the container: {env}"

    def test_extra_env_is_passed(self, tmp_path: Path) -> None:
        spec = _spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x", "extra_env": {"DEBUG": "1"}},
        )
        assert self._container_env(spec)["DEBUG"] == "1"

    def test_capsule_volume_mounted(self, tmp_path: Path) -> None:
        spec = _spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x"},
        )
        argv = self._run_with_recorded_argv(spec)
        expected_mount = f"{spec.capsule_dir}:/novafabric/capsule"
        assert "-v" in argv
        assert expected_mount in argv

    def test_a_relative_capsule_dir_is_mounted_by_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `--output-dir .` gives a capsule_dir that is a bare run id, which
        # docker would read as the name of a volume.
        monkeypatch.chdir(tmp_path)
        run_dir = Path("01TESTDOCKER0000000000000000")
        run_dir.mkdir()
        spec = replace(
            _spec(tmp_path, ["python", "agent.py"], runner_options={"image": "x"}),
            capsule_dir=run_dir,
        )
        argv = self._run_with_recorded_argv(spec)
        assert f"{tmp_path.resolve() / run_dir}:/novafabric/capsule" in argv

    def test_extra_volumes_are_mounted(self, tmp_path: Path) -> None:
        argv = self._run_with_recorded_argv(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={
                "image": "x",
                "extra_volumes": ["/host/a:/c/a:ro", "/host/b:/c/b"],
            },
        ))
        # Both extra volumes should appear after a -v flag.
        assert "/host/a:/c/a:ro" in argv
        assert "/host/b:/c/b" in argv

    def test_network_option_passed(self, tmp_path: Path) -> None:
        argv = self._run_with_recorded_argv(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x", "network": "host"},
        ))
        idx = argv.index("--network")
        assert argv[idx + 1] == "host"

    def test_user_option_passed(self, tmp_path: Path) -> None:
        argv = self._run_with_recorded_argv(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x", "user": "1000:1000"},
        ))
        idx = argv.index("--user")
        assert argv[idx + 1] == "1000:1000"

    def test_workdir_option_passed(self, tmp_path: Path) -> None:
        argv = self._run_with_recorded_argv(_spec(
            tmp_path, ["python", "agent.py"],
            runner_options={"image": "x", "workdir": "/work"},
        ))
        idx = argv.index("--workdir")
        assert argv[idx + 1] == "/work"


class TestDockerRunnerErrorPaths:
    def test_missing_image_returns_failed_setup(self, tmp_path: Path) -> None:
        result = DockerRunner().run(_spec(tmp_path, ["python"]))
        assert result.exit_code == 127
        assert result.runner_status == "failed_setup"
        assert "image" in (result.runner_error or "").lower()

    def test_docker_exit_125_marked_as_failed_setup(self, tmp_path: Path) -> None:
        completed = subprocess.CompletedProcess(
            args=[], returncode=125,
            stdout=b"", stderr=b"docker: Error response from daemon: pull access denied\n",
        )
        with patch("subprocess.run", return_value=completed):
            result = DockerRunner().run(_spec(
                tmp_path, ["python", "x.py"],
                runner_options={"image": "private/image:tag"},
            ))
        assert result.exit_code == 125
        assert result.runner_status == "failed_setup"

    def test_workload_nonzero_exit_marked_completed(self, tmp_path: Path) -> None:
        """If the container ran the workload and the workload failed
        (non-125 exit), runner_status is still 'completed' — the
        runner did its job, the workload didn't."""
        completed = subprocess.CompletedProcess(
            args=[], returncode=42,
            stdout=b"out", stderr=b"err",
        )
        with patch("subprocess.run", return_value=completed):
            result = DockerRunner().run(_spec(
                tmp_path, ["x"], runner_options={"image": "i"},
            ))
        assert result.exit_code == 42
        assert result.runner_status == "completed"
        assert result.stdout == b"out"
        assert result.stderr == b"err"

    def test_timeout_returns_124_and_timeout_status(self, tmp_path: Path) -> None:
        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["docker"], timeout=0.5),
        ):
            result = DockerRunner().run(_spec(
                tmp_path, ["x"], runner_options={"image": "i"},
                timeout_s=0.5,
            ))
        assert result.exit_code == 124
        assert result.runner_status == "timeout"
        assert result.runner_error is not None

    def test_metadata_includes_image(self, tmp_path: Path) -> None:
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"", stderr=b"",
        )
        with patch("subprocess.run", return_value=completed):
            result = DockerRunner().run(_spec(
                tmp_path, ["x"], runner_options={"image": "myorg/agent:tag"},
            ))
        assert result.runner_metadata.get("image") == "myorg/agent:tag"


class TestCoercionHelpers:
    """Runner options arrive in two shapes and both must survive.

    A YAML spec supplies real lists and dicts. The CLI's ``--runner-option
    k=v`` supplies **strings**, because that is all a shell argument can be.
    Discarding the string form silently dropped every option a CLI user
    passed: `--runner-option volumes=/host:/work` mounted nothing, and the
    container then failed with `can't open file '/work/payload.py'` — a
    misconfiguration reported as a workload error.
    """

    def test_coerce_str_dict_filters_junk(self) -> None:
        assert _coerce_str_dict("not a dict") == {}, "no k=v pair, nothing to take"
        assert _coerce_str_dict({"a": 1}) == {"a": "1"}
        assert _coerce_str_dict(7) == {}
        assert _coerce_str_dict(None) == {}

    def test_coerce_str_dict_parses_the_cli_string_form(self) -> None:
        assert _coerce_str_dict("a=1,b=2") == {"a": "1", "b": "2"}
        assert _coerce_str_dict(" a = 1 ") == {"a": "1"}, "shell quoting leaves spaces"

    def test_coerce_str_list_filters_junk(self) -> None:
        assert _coerce_str_list(["a", 1]) == ["a", "1"]
        assert _coerce_str_list(7) == []
        assert _coerce_str_list(None) == []

    def test_coerce_str_list_parses_the_cli_string_form(self) -> None:
        """The regression that a real Docker run exposed."""
        assert _coerce_str_list("/host:/work") == ["/host:/work"]
        assert _coerce_str_list("a,b") == ["a", "b"]
        assert _coerce_str_list("a, ,b") == ["a", "b"], "empty items dropped"
        assert _coerce_str_list("") == []


class TestNonRootSafetyDefaults:
    """Anti-patterns from ADR-0025 §Anti-patterns: docker runner must
    NOT auto-add --privileged, --pid host, etc. We assert the argv
    does NOT contain these even when the user provides no options
    that explicitly forbid them."""

    def test_no_privileged_flag_by_default(self, tmp_path: Path) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
        captured: list[list[str]] = []
        with patch("subprocess.run", side_effect=lambda a, **k: (captured.append(a), completed)[1]):
            DockerRunner().run(_spec(
                tmp_path, ["x"], runner_options={"image": "i"},
            ))
        argv = captured[0]
        assert "--privileged" not in argv
        assert "--pid" not in argv
        assert "--ipc" not in argv
        assert "host" not in argv  # no implicit --network host

    def test_docker_socket_not_mounted(self, tmp_path: Path) -> None:
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
        captured: list[list[str]] = []
        with patch("subprocess.run", side_effect=lambda a, **k: (captured.append(a), completed)[1]):
            DockerRunner().run(_spec(
                tmp_path, ["x"], runner_options={"image": "i"},
            ))
        argv = captured[0]
        assert not any("docker.sock" in a for a in argv), (
            f"docker socket leaked into argv: {argv}"
        )


_VALID_DIGEST = "sha256:" + "a" * 64


def _docker_available() -> bool:
    with patch("shutil.which", return_value="/usr/bin/docker"):
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"24.0.7\n", stderr=b""
        )
        with patch("subprocess.run", return_value=completed):
            ok, _ = DockerRunner().supports()
    return ok


class TestRunEvalContainer:
    """Unit tests for DockerRunner.run_eval_container() (ADR-0033 E-4)."""

    def _docker_ok(self) -> tuple:
        return (
            patch("shutil.which", return_value="/usr/bin/docker"),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=b"24.0.7\n", stderr=b""
                ),
            ),
        )

    def _run(
        self,
        capsule_path: Path,
        *,
        digest: str = _VALID_DIGEST,
        image_ref: str = "ghcr.io/org/eval:v1",
        command: list[str] | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float | None = None,
        subprocess_result: subprocess.CompletedProcess | None = None,
    ) -> tuple[list[list[str]], tuple[int, bytes, bytes]]:
        """Helper: run run_eval_container with docker mocked as available,
        capture all subprocess.run call args, return them + the result."""
        if command is None:
            command = ["python", "-m", "suite", "--capsule", "/novafabric/eval-capsule"]
        if subprocess_result is None:
            subprocess_result = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b'{"ok": true}', stderr=b""
            )

        calls: list[list[str]] = []
        call_count = 0

        def _side_effect(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            nonlocal call_count
            call_count += 1
            calls.append(argv)
            self._client_env = kwargs.get("env")
            # First call is supports() → docker info; subsequent call is docker run.
            if call_count == 1:
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=b"24.0.7\n", stderr=b""
                )
            return subprocess_result

        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", side_effect=_side_effect):
            result = DockerRunner().run_eval_container(
                image_ref=image_ref,
                digest=digest,
                capsule_path=capsule_path,
                command=command,
                env=env,
                timeout_s=timeout_s,
            )
        return calls, result

    def test_bad_digest_format_raises_container_eval_error(self, tmp_path: Path) -> None:
        dr = DockerRunner()
        with pytest.raises(ContainerEvalError, match="sha256"):
            dr.run_eval_container(
                image_ref="ghcr.io/org/eval:v1",
                digest="notadigest",
                capsule_path=tmp_path,
                command=["python", "-m", "suite"],
            )

    def test_digest_without_sha256_prefix_raises(self, tmp_path: Path) -> None:
        dr = DockerRunner()
        with pytest.raises(ContainerEvalError):
            dr.run_eval_container(
                image_ref="ghcr.io/org/eval:v1",
                digest="abc123def456",
                capsule_path=tmp_path,
                command=["run"],
            )

    def test_docker_unavailable_raises_container_eval_error(self, tmp_path: Path) -> None:
        with patch("shutil.which", return_value=None):
            dr = DockerRunner()
            with pytest.raises(ContainerEvalError, match="not available"):
                dr.run_eval_container(
                    image_ref="ghcr.io/org/eval:v1",
                    digest=_VALID_DIGEST,
                    capsule_path=tmp_path,
                    command=["run"],
                )

    def test_uses_pinned_image_ref_with_digest(self, tmp_path: Path) -> None:
        calls, _ = self._run(
            tmp_path,
            image_ref="ghcr.io/org/eval:v1",
            digest=_VALID_DIGEST,
        )
        # calls[0] = docker info (supports), calls[1] = docker run
        run_argv = calls[1]
        expected_image = f"ghcr.io/org/eval:v1@{_VALID_DIGEST}"
        assert expected_image in run_argv, (
            f"expected pinned ref {expected_image!r} in argv: {run_argv}"
        )

    def test_capsule_mounted_readonly_at_eval_path(self, tmp_path: Path) -> None:
        capsule_dir = tmp_path / "mycapsule"
        capsule_dir.mkdir()
        calls, _ = self._run(capsule_dir)
        run_argv = calls[1]
        expected_mount = f"{capsule_dir}:/novafabric/eval-capsule:ro"
        assert "-v" in run_argv
        assert expected_mount in run_argv, (
            f"expected ro mount {expected_mount!r} in argv: {run_argv}"
        )

    def test_a_relative_eval_capsule_path_is_mounted_by_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        Path("mycapsule").mkdir()
        calls, _ = self._run(Path("mycapsule"))
        expected = f"{tmp_path.resolve() / 'mycapsule'}:/novafabric/eval-capsule:ro"
        assert expected in calls[1], calls[1]

    def test_extra_env_passed_as_e_flags(self, tmp_path: Path) -> None:
        calls, _ = self._run(tmp_path, env={"SUITE_LEVEL": "2", "DEBUG": "1"})
        run_argv = calls[1]
        # Named on the command line, valued in the docker client's environment.
        assert container_env(run_argv, self._client_env) == {"SUITE_LEVEL": "2", "DEBUG": "1"}
        assert "SUITE_LEVEL=2" not in run_argv and "DEBUG=1" not in run_argv

    def test_command_appended_after_image(self, tmp_path: Path) -> None:
        cmd = ["python", "-m", "gaia_eval", "--level", "1"]
        calls, _ = self._run(tmp_path, command=cmd)
        run_argv = calls[1]
        image_ref = f"ghcr.io/org/eval:v1@{_VALID_DIGEST}"
        img_idx = run_argv.index(image_ref)
        assert run_argv[img_idx + 1:] == cmd

    def test_returns_exit_code_stdout_stderr(self, tmp_path: Path) -> None:
        proc = subprocess.CompletedProcess(
            args=[], returncode=42, stdout=b"out-data", stderr=b"err-data"
        )
        _, result = self._run(tmp_path, subprocess_result=proc)
        assert result == (42, b"out-data", b"err-data")

    def test_docker_exit_125_raises_container_eval_error(self, tmp_path: Path) -> None:
        proc = subprocess.CompletedProcess(
            args=[], returncode=125,
            stdout=b"", stderr=b"docker: manifest digest mismatch\n",
        )
        with pytest.raises(ContainerEvalError, match="setup failure"):
            self._run(tmp_path, subprocess_result=proc)

    def test_timeout_raises_container_eval_error(self, tmp_path: Path) -> None:
        call_count = 0

        def _side(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=b"24.0.7\n", stderr=b""
                )
            raise subprocess.TimeoutExpired(cmd=["docker"], timeout=0.1)

        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", side_effect=_side):
            with pytest.raises(ContainerEvalError, match="deadline"):
                DockerRunner().run_eval_container(
                    image_ref="ghcr.io/org/eval:v1",
                    digest=_VALID_DIGEST,
                    capsule_path=tmp_path,
                    command=["run"],
                    timeout_s=0.1,
                )

    def test_no_privileged_or_host_net_in_eval_argv(self, tmp_path: Path) -> None:
        calls, _ = self._run(tmp_path)
        run_argv = calls[1]
        assert "--privileged" not in run_argv
        assert "--pid" not in run_argv
        assert "--network" not in run_argv

    def test_run_uses_rm_flag(self, tmp_path: Path) -> None:
        calls, _ = self._run(tmp_path)
        run_argv = calls[1]
        assert "--rm" in run_argv


class TestDockerClientOutputAndCleanup:
    """The ``docker run`` client's output is capped, and eval containers are removed."""

    def test_each_stream_is_capped_and_the_drop_is_counted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", 10)
        proc, truncated = _run_bounded(
            [sys.executable, "-c", "print('x' * 100)"], timeout=60, env=dict(os.environ)
        )
        assert proc.returncode == 0
        assert proc.stdout.startswith(b"x" * 10 + b"\n[novafabric] 91 byte(s) of stdout")
        assert truncated == {
            "stdout_truncated_bytes": 91,
            "output_capture": "incomplete",
            "incomplete_streams": ["stdout"],
        }

    def test_a_deadline_kills_the_client_and_keeps_what_it_wrote(self) -> None:
        code = "import time; print('early', flush=True); time.sleep(60)"
        with pytest.raises(subprocess.TimeoutExpired) as exc_info:
            _run_bounded([sys.executable, "-c", code], timeout=10, env=dict(os.environ))
        assert b"early" in exc_info.value.stdout

    def test_a_deadline_keeps_the_record_of_what_was_not_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        docker = tmp_path / "docker"
        docker.write_text(
            '#!/bin/sh\n[ "$1" = run ] || exit 0\nyes word | head -c 5000\nexec sleep 60\n'
        )
        docker.chmod(0o755)
        monkeypatch.setattr(_local, "OUTPUT_CAP_BYTES", 100)
        result = DockerRunner(docker_bin=str(docker)).run(RunnerJobSpec(
            run_id="01RUN", command=["true"], capsule_dir=tmp_path, env={},
            runner_options={"image": "img:1"}, timeout_s=3,
        ))
        assert result.runner_status == "timeout"
        # stderr too: what the killed client had not read yet is not known.
        assert result.runner_metadata["incomplete_streams"] == ["stdout", "stderr"]
        assert result.runner_metadata["stdout_truncated_bytes"] == 4900

    def test_an_interrupted_run_stores_no_output_and_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def stopped(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            if argv[1] == "run":
                raise KeyboardInterrupt
            return subprocess.CompletedProcess(argv, 0, b"24.0.7\n", b"")

        docker = tmp_path / "docker"
        docker.write_text("#!/bin/sh\n")
        docker.chmod(0o755)
        monkeypatch.setattr(_docker, "_run_bounded", stopped)
        with pytest.raises(KeyboardInterrupt) as exc_info:
            DockerRunner(docker_bin=str(docker)).run(RunnerJobSpec(
                run_id="01RUN", command=["true"], capsule_dir=tmp_path, env={},
                runner_options={"image": "img:1"}, timeout_s=3,
            ))
        result = interrupted_result(exc_info.value)
        assert result is not None
        assert (result.stdout, result.stderr) == (b"", b"")
        assert result.runner_metadata["incomplete_streams"] == ["stdout", "stderr"]

    def test_an_eval_result_is_returned_when_a_held_pipe_drops_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        docker = tmp_path / "docker"
        docker.write_text('#!/bin/sh\n[ "$1" = run ] || exit 0\necho done; setsid sleep 3 &\n')
        docker.chmod(0o755)
        monkeypatch.setattr(_docker, "_DRAIN_TIMEOUT_S", 0.5)
        result = DockerRunner(docker_bin=str(docker)).run_eval_container(
            image_ref="ghcr.io/org/eval:v1", digest=_VALID_DIGEST,
            capsule_path=tmp_path, command=["run"],
        )
        assert result[:2] == (0, b"done\n")

    @pytest.mark.parametrize(
        "stop", [subprocess.TimeoutExpired(cmd=["docker"], timeout=1), KeyboardInterrupt()]
    )
    def test_a_stopped_eval_container_is_removed(
        self, tmp_path: Path, stop: BaseException
    ) -> None:
        calls: list[list[str]] = []

        def fake(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[bytes]:
            calls.append(argv)
            if argv[1] == "run":
                raise stop
            return subprocess.CompletedProcess(argv, 0, b"24.0.7\n", b"")

        expected = ContainerEvalError if isinstance(stop, Exception) else KeyboardInterrupt
        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", side_effect=fake), pytest.raises(expected):
            DockerRunner().run_eval_container(
                image_ref="ghcr.io/org/eval:v1", digest=_VALID_DIGEST,
                capsule_path=tmp_path, command=["run"],
            )
        (run_argv,) = [c for c in calls if c[1] == "run"]
        name = run_argv[run_argv.index("--name") + 1]
        assert [run_argv[0], "rm", "-f", name] in calls

    def test_cut_off_eval_output_is_not_read_as_a_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            _docker,
            "_run_bounded",
            lambda argv, **_kw: (
                subprocess.CompletedProcess(argv, 0, b'{"ok": true}', b""),
                {"stdout_truncated_bytes": 5},
            ),
        )
        ok = subprocess.CompletedProcess([], 0, b"24.0.7\n", b"")
        with patch("shutil.which", return_value="/usr/bin/docker"), \
             patch("subprocess.run", return_value=ok), \
             pytest.raises(ContainerEvalError, match="cut off"):
            DockerRunner().run_eval_container(
                image_ref="ghcr.io/org/eval:v1", digest=_VALID_DIGEST,
                capsule_path=tmp_path, command=["run"],
            )


def _require_live_docker_daemon() -> None:
    """Skip without a docker CLI or daemon; a probe that fails while the daemon answers fails."""
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available; skipping live smoke")
    ok, reason = DockerRunner().supports()
    if ok:
        return
    # ``supports()`` gives ``docker info`` 5 s, which a busy runner can miss: try once
    # more with longer, and keep what docker said.
    from _docker_image import container_start_failed, run_docker

    try:
        again = run_docker("info", "--format", "{{.ServerVersion}}", timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        stderr = getattr(exc, "stderr", None) or b""
        container_start_failed("docker CLI probe", f"{reason}; again: {exc} {stderr!r}")
    if again.returncode != 0:
        said = again.stderr.strip()
        container_start_failed("docker CLI probe", f"{reason}; again: exit {again.returncode}: {said}")
    warnings.warn(f"docker probe passed only on the second try: {reason}", stacklevel=2)


@pytest.fixture
def live_docker_daemon() -> None:
    _require_live_docker_daemon()


class TestLiveSmokeProbe:
    def test_a_failed_probe_is_not_a_skip_while_the_daemon_answers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import _docker_image

        monkeypatch.setattr(_docker_image, "docker_daemon_answers", lambda: True)
        monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/docker")
        monkeypatch.setattr(DockerRunner, "supports", lambda _self: (False, "probe timed out"))
        retry = subprocess.CompletedProcess([], 1, "", "Cannot connect: socket is busy")
        monkeypatch.setattr(_docker_image, "run_docker", lambda *a, **k: retry)
        # BaseException, then the exact type: a skip raised here must fail this test,
        # not skip it.
        with pytest.raises(BaseException) as caught:  # noqa: PT011
            _require_live_docker_daemon()
        assert caught.type is pytest.fail.Exception
        assert "probe timed out" in str(caught.value)
        assert "socket is busy" in str(caught.value)

    def test_a_probe_that_only_missed_its_5_seconds_gets_one_longer_try(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import _docker_image

        seen: list[int] = []

        def answer(*args: str, timeout: int, **kwargs: object) -> subprocess.CompletedProcess:
            seen.append(timeout)
            return subprocess.CompletedProcess([], 0, "29.0.0\n", "")

        monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/docker")
        monkeypatch.setattr(DockerRunner, "supports", lambda _self: (False, "probe timed out"))
        monkeypatch.setattr(_docker_image, "run_docker", answer)
        with pytest.warns(UserWarning, match="probe timed out"):
            _require_live_docker_daemon()
        assert seen == [30]


@pytest.mark.usefixtures("live_docker_daemon")
class TestDockerRunnerLiveSmoke:
    """Needs a reachable docker daemon. Catches integration issues that mocked
    tests miss (image pull, volume mounting actually works on this OS, etc.).
    The probe runs with the test, not at collection."""

    def test_alpine_echo_succeeds(self, tmp_path: Path) -> None:
        from _docker_image import skip_if_image_rate_limited

        skip_if_image_rate_limited("alpine:3.20")  # registry rate limit => image unavailable
        result = DockerRunner().run(_spec(
            tmp_path, ["echo", "hello"],
            runner_options={"image": "alpine:3.20"},
            timeout_s=60.0,
        ))
        assert result.exit_code == 0, (
            f"runner_status={result.runner_status} "
            f"stderr={result.stderr.decode(errors='replace')}"
        )
        assert b"hello" in result.stdout


def test_a_proxy_login_is_not_put_on_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = "http://user:" + "NOTREAL0pw" + "@proxy.invalid:3128"
    seen: dict[str, Any] = {}

    def run(argv: list[str], *, timeout: float, env: dict[str, str]) -> Any:
        path = argv[argv.index("--env-file") + 1]
        seen.update(argv=argv, path=path, file=Path(path).read_text(encoding="utf-8"),
                    mode=os.stat(path).st_mode & 0o777)
        return "done", {}

    monkeypatch.setattr(_docker, "_run_bounded", run)
    logins = _docker._env_file_values({"HTTP_PROXY": proxy, "NO_PROXY": "a@b", "A": "1"}, {})
    assert logins == {"HTTP_PROXY": proxy}

    _docker._run_with_env_file(
        "docker run --rm img".split(), timeout=1, env={}, private=logins
    )

    assert "NOTREAL0pw" not in " ".join(seen["argv"])
    assert seen["argv"][:3] == ["docker", "run", "--env-file"]
    assert seen["argv"][-1] == "img"
    assert seen["file"] == f"HTTP_PROXY={proxy}\n"
    assert seen["mode"] == 0o600
    assert not Path(seen["path"]).exists()


def test_a_snap_docker_is_given_an_env_file_it_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    linked = tmp_path / "docker"
    linked.symlink_to("/snap/bin/docker")
    seen: dict[str, Any] = {}

    def run(argv: list[str], *, timeout: float, env: dict[str, str]) -> Any:
        path = Path(argv[argv.index("--env-file") + 1])
        seen.update(path=path, mode=path.stat().st_mode & 0o777)
        return "done", {}

    monkeypatch.setattr(_docker, "_run_bounded", run)

    def file_for(found: str) -> Path:
        monkeypatch.setattr(_docker.shutil, "which", lambda name: found)
        _docker._run_with_env_file(
            ["docker-bin", "run", "img"], timeout=1, env={}, private={"A": "b"}
        )
        assert seen["mode"] == 0o600 and not seen["path"].exists()
        return seen["path"]

    for snap in ("/snap/bin/docker", "/var/lib/snapd/snap/bin/docker", str(linked)):
        path = file_for(snap)
        assert path.parent == home and not path.name.startswith(".")
    assert file_for(str(tmp_path / "plain")).parent == Path(tempfile.gettempdir())


def test_registry_logins_are_not_put_on_the_command_line() -> None:
    secret = "NOTREAL" + "0auth"
    logins = '{\n  "auths": {"r.invalid": {"auth": "' + secret + '"}}\n}'
    container = {
        "DOCKER_AUTH_CONFIG": logins,
        "DOCKER_PASSWORD": secret,
        "DOCKER_HOST": "tcp://docker:2375",
    }

    private = _docker._env_file_values(container, {})
    flags, _ = _docker.docker_env_args(
        {key: value for key, value in container.items() if key not in private}, {}
    )

    assert private["DOCKER_AUTH_CONFIG"] == '{"auths":{"r.invalid":{"auth":"' + secret + '"}}}'
    assert private["DOCKER_PASSWORD"] == secret
    assert flags == ["-e", "DOCKER_HOST=tcp://docker:2375"]


def test_a_credential_with_a_line_break_is_passed_by_name() -> None:
    secret = "NOTREAL" + "0pass\n"
    container = {"DOCKER_PASSWORD": secret}

    private = _docker._env_file_values(container, {})
    flags, client_env = _docker.docker_env_args(container, {})

    assert private == {}  # an env file holds one line a variable
    assert flags == ["-e", "DOCKER_PASSWORD"]
    assert client_env["DOCKER_PASSWORD"] == secret


def test_registry_logins_the_client_already_has_are_named_only() -> None:
    held = {"DOCKER_AUTH_CONFIG": '{\n"auths": {}\n}'}

    assert _docker._env_file_values(held, held) == {}
    assert _docker.docker_env_args(held, held)[0] == ["-e", "DOCKER_AUTH_CONFIG"]


def test_a_proxy_login_the_client_already_has_is_named_only() -> None:
    proxy = "http://user:" + "NOTREAL0pw" + "@proxy.invalid:3128"

    flags, client_env = _docker.docker_env_args({"HTTPS_PROXY": proxy}, {"HTTPS_PROXY": proxy})

    assert flags == ["-e", "HTTPS_PROXY"]
    assert client_env["HTTPS_PROXY"] == proxy
