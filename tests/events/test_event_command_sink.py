"""Local command sink: opt-in, bounded, fail-safe, no recursion (ADR-0137 D3/D4, P2).

The commands are tiny Python scripts run with ``sys.executable``, so the tests
need no shell and behave the same on every CI runner.
"""

from __future__ import annotations

import json
import logging
import shlex
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.events.command_sink import (
    CHILD_ENV_DROP,
    MAX_COMMAND_TIMEOUT_S,
    CommandSink,
)
from novafabric.events.emitter import (
    EventsConfig,
    LifecycleEventEmitter,
    build_emitter_from_env,
    build_sink,
    load_config_from_env,
)
from novafabric.events.model import EventType, LifecycleEvent, Subject, SubjectKind
from novafabric.events.signing import verify_record
from novafabric.events.sinks import (
    DEFAULT_TIMEOUT_S,
    MAX_RETRIES_CAP,
    FileSink,
    MultiSink,
    is_outbound,
)

runner = CliRunner()

_RECORD = {"type": "capsule.created", "subject": {"kind": "capsule", "ref": "run-abc"}}


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def _recorder(tmp_path: Path) -> tuple[list[str], Path]:
    """A command that appends its stdin to an output file; returns (argv, output)."""
    script = _script(
        tmp_path,
        "record.py",
        "import sys\n"
        "with open(sys.argv[1], 'ab') as fh:\n"
        "    fh.write(sys.stdin.buffer.read())\n",
    )
    out = tmp_path / "received.jsonl"
    return [sys.executable, str(script), str(out)], out


def _failer(tmp_path: Path, status: int) -> tuple[list[str], Path]:
    """A command that counts its runs in a file and exits with *status*."""
    script = _script(
        tmp_path,
        "fail.py",
        "import sys\n"
        "with open(sys.argv[1], 'a') as fh:\n"
        "    fh.write('run\\n')\n"
        "sys.exit(int(sys.argv[2]))\n",
    )
    counter = tmp_path / "runs.txt"
    return [sys.executable, str(script), str(counter), str(status)], counter


def _runs(counter: Path) -> int:
    return len(counter.read_text().splitlines()) if counter.exists() else 0


def _received(out: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]


def _event(payload: dict[str, Any] | None = None) -> LifecycleEvent:
    return LifecycleEvent(
        type=EventType.CAPSULE_CREATED,
        subject=Subject(kind=SubjectKind.CAPSULE, ref="run-abc"),
        payload=payload or {"status": "success"},
    )


# --------------------------------------------------------------------------- sink


class TestDelivery:
    def test_command_receives_the_event_as_one_json_line_on_stdin(
        self, tmp_path: Path
    ) -> None:
        argv, out = _recorder(tmp_path)
        result = CommandSink(argv).deliver(_RECORD)
        assert result.ok is True
        assert result.attempts == 1
        raw = out.read_bytes()
        assert raw.endswith(b"\n")
        assert raw.count(b"\n") == 1
        assert _received(out) == [_RECORD]

    def test_non_ascii_text_reaches_the_command_as_utf8(self, tmp_path: Path) -> None:
        argv, out = _recorder(tmp_path)
        record = {"type": "capsule.created", "subject": {"kind": "capsule", "ref": "run-é"}}
        assert CommandSink(argv).deliver(record).ok is True
        assert _received(out)[0]["subject"]["ref"] == "run-é"

    def test_send_delivers(self, tmp_path: Path) -> None:
        argv, out = _recorder(tmp_path)
        CommandSink(argv).send(_RECORD)
        assert _received(out) == [_RECORD]

    def test_command_sink_counts_as_outbound(self, tmp_path: Path) -> None:
        argv, _ = _recorder(tmp_path)
        assert is_outbound(CommandSink(argv)) is True


class TestFailure:
    def test_non_zero_exit_is_retried_a_bounded_number_of_times(
        self, tmp_path: Path
    ) -> None:
        argv, counter = _failer(tmp_path, 3)
        result = CommandSink(argv, max_retries=2, backoff_s=0).deliver(_RECORD)
        assert result.ok is False
        assert result.attempts == 3
        assert result.error == "exit status 3"
        assert _runs(counter) == 3

    def test_retry_count_is_capped(self, tmp_path: Path) -> None:
        argv, counter = _failer(tmp_path, 1)
        sink = CommandSink(argv, max_retries=99, backoff_s=0)
        assert sink.max_retries == MAX_RETRIES_CAP
        result = sink.deliver(_RECORD)
        assert result.attempts == MAX_RETRIES_CAP + 1
        assert _runs(counter) == MAX_RETRIES_CAP + 1

    def test_negative_retry_count_means_one_attempt(self, tmp_path: Path) -> None:
        argv, counter = _failer(tmp_path, 1)
        result = CommandSink(argv, max_retries=-4, backoff_s=0).deliver(_RECORD)
        assert result.attempts == 1
        assert _runs(counter) == 1

    def test_a_missing_command_fails_once_without_retrying(self, tmp_path: Path) -> None:
        missing = tmp_path / "no-such-hook"
        result = CommandSink([str(missing)], max_retries=2, backoff_s=0).deliver(_RECORD)
        assert result.ok is False
        assert result.attempts == 1
        assert result.error is not None
        assert result.error.startswith("cannot start command:")

    def test_a_non_executable_file_fails_without_raising(self, tmp_path: Path) -> None:
        plain = _script(tmp_path, "hook.txt", "not a program\n")
        plain.chmod(0o644)
        result = CommandSink([str(plain)], max_retries=2, backoff_s=0).deliver(_RECORD)
        assert result.ok is False
        assert result.attempts == 1
        assert result.error is not None
        assert result.error.startswith("cannot start command:")

    def test_a_command_past_its_timeout_is_killed_and_reported(
        self, tmp_path: Path
    ) -> None:
        script = _script(tmp_path, "slow.py", "import time\ntime.sleep(30)\n")
        sink = CommandSink(
            [sys.executable, str(script)], timeout_s=0.5, max_retries=0, backoff_s=0
        )
        started = time.monotonic()
        result = sink.deliver(_RECORD)
        assert time.monotonic() - started < 20
        assert result.ok is False
        assert result.error == "timed out after 0.5s"

    def test_send_never_raises_on_failure(self, tmp_path: Path) -> None:
        argv, _ = _failer(tmp_path, 2)
        CommandSink(argv, max_retries=0).send(_RECORD)  # must not raise

    def test_an_unserializable_record_is_reported_not_raised(
        self, tmp_path: Path
    ) -> None:
        argv, counter = _failer(tmp_path, 0)
        result = CommandSink(argv).deliver({"bad": object()})
        assert result.ok is False
        assert result.error is not None
        assert "cannot serialize" in result.error
        assert _runs(counter) == 0

    def test_failure_log_names_the_executable_but_not_its_arguments(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        argv, _ = _failer(tmp_path, 1)
        argv.append("--token=tok-DO-NOT-LOG")
        with caplog.at_level(logging.WARNING, logger="novafabric.events.command_sink"):
            CommandSink(argv, max_retries=0).deliver(_RECORD)
        assert "tok-DO-NOT-LOG" not in caplog.text
        assert Path(sys.executable).name in caplog.text
        assert "exit status 1" in caplog.text


class TestBounds:
    def test_empty_command_is_refused(self) -> None:
        with pytest.raises(ValueError, match="needs a command"):
            CommandSink([])
        with pytest.raises(ValueError, match="needs a command"):
            CommandSink([""])

    @pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
    def test_unusable_timeout_falls_back_to_the_default(self, bad: float) -> None:
        assert CommandSink(["hook"], timeout_s=bad).timeout_s == DEFAULT_TIMEOUT_S

    def test_timeout_is_capped(self) -> None:
        assert CommandSink(["hook"], timeout_s=10_000).timeout_s == MAX_COMMAND_TIMEOUT_S

    def test_timeout_inside_the_bound_is_kept(self) -> None:
        assert CommandSink(["hook"], timeout_s=2.5).timeout_s == 2.5


class TestChildEnvironment:
    def _env_dump(self, tmp_path: Path) -> tuple[list[str], Path]:
        script = _script(
            tmp_path,
            "env.py",
            "import json, os, sys\n"
            "with open(sys.argv[1], 'w') as fh:\n"
            "    json.dump(sorted(os.environ), fh)\n",
        )
        out = tmp_path / "env.json"
        return [sys.executable, str(script), str(out)], out

    def test_command_and_signing_secret_are_not_inherited(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv, out = self._env_dump(tmp_path)
        monkeypatch.setenv("NOVA_EVENTS_COMMAND", "nova events emit --type x")
        monkeypatch.setenv("NOVA_EVENTS_SIGN_SECRET", "shared-secret")
        monkeypatch.setenv("NOVA_TEST_KEEP_ME", "1")
        assert CommandSink(argv).deliver(_RECORD).ok is True
        names = set(json.loads(out.read_text()))
        assert "NOVA_TEST_KEEP_ME" in names
        assert names.isdisjoint(CHILD_ENV_DROP)

    def test_an_explicit_environment_is_filtered_too(self, tmp_path: Path) -> None:
        argv, out = self._env_dump(tmp_path)
        env = {"NOVA_EVENTS_COMMAND": "loop", "ONLY_THIS": "1"}
        assert CommandSink(argv, env=env).deliver(_RECORD).ok is True
        names = set(json.loads(out.read_text()))
        assert "ONLY_THIS" in names
        assert "NOVA_EVENTS_COMMAND" not in names


# ------------------------------------------------------------------------- config


class TestConfig:
    def test_unset_command_configures_no_command_sink(self) -> None:
        config = load_config_from_env({})
        assert config.command == ()
        assert config.enabled is False

    def test_blank_command_configures_no_command_sink(self) -> None:
        assert load_config_from_env({"NOVA_EVENTS_COMMAND": "   "}).command == ()

    def test_command_is_split_like_a_posix_shell(self) -> None:
        config = load_config_from_env(
            {"NOVA_EVENTS_COMMAND": "/opt/hooks/on-event --label 'nightly run'"}
        )
        assert config.command == ("/opt/hooks/on-event", "--label", "nightly run")
        assert config.enabled is True

    def test_unparseable_command_is_ignored_with_a_warning_that_hides_it(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="novafabric.events.emitter"):
            config = load_config_from_env(
                {"NOVA_EVENTS_COMMAND": "hook --token=tok-SECRET 'unclosed"}
            )
        assert config.command == ()
        assert config.enabled is False
        assert "NOVA_EVENTS_COMMAND" in caplog.text
        assert "tok-SECRET" not in caplog.text

    def test_command_only_builds_a_command_sink(self) -> None:
        sink = build_sink(EventsConfig(command=("hook",)))
        assert isinstance(sink, CommandSink)

    def test_command_takes_the_shared_timeout_and_retries(self) -> None:
        sink = build_sink(EventsConfig(command=("hook",), timeout_s=1.5, max_retries=1))
        assert isinstance(sink, CommandSink)
        assert sink.timeout_s == 1.5
        assert sink.max_retries == 1

    def test_log_and_command_fan_out(self, tmp_path: Path) -> None:
        sink = build_sink(
            EventsConfig(log_path=tmp_path / "events.jsonl", command=("hook",))
        )
        assert isinstance(sink, MultiSink)

    def test_emitter_from_env_is_enabled_by_a_command_alone(self) -> None:
        emitter = build_emitter_from_env({"NOVA_EVENTS_COMMAND": "hook"})
        assert emitter.enabled is True


# -------------------------------------------------------------------- end to end


class TestThroughTheEmitter:
    def test_local_only_keys_stay_in_the_log_and_never_reach_the_command(
        self, tmp_path: Path
    ) -> None:
        argv, out = _recorder(tmp_path)
        log = tmp_path / "events.jsonl"
        emitter = LifecycleEventEmitter(
            MultiSink([FileSink(log), CommandSink(argv)])
        )
        emitter.emit(_event({"status": "success", "capsule_dir": "/data/capsules/abc"}))
        local = json.loads(log.read_text().splitlines()[0])
        sent = _received(out)[0]
        assert local["payload"]["capsule_dir"] == "/data/capsules/abc"
        assert "capsule_dir" not in sent["payload"]
        assert sent["event_id"] == local["event_id"]

    def test_signed_events_verify_at_the_command(self, tmp_path: Path) -> None:
        argv, out = _recorder(tmp_path)
        emitter = LifecycleEventEmitter(
            build_sink(EventsConfig(command=tuple(argv))), sign_secret=b"k-123"
        )
        emitter.emit(_event())
        sent = _received(out)[0]
        assert sent["signature"]["alg"] == "hmac-sha256"
        assert verify_record(sent, b"k-123") is True

    def test_a_failing_command_does_not_stop_the_log(self, tmp_path: Path) -> None:
        argv, _ = _failer(tmp_path, 1)
        log = tmp_path / "events.jsonl"
        emitter = LifecycleEventEmitter(
            MultiSink([CommandSink(argv, max_retries=0), FileSink(log)])
        )
        emitter.emit(_event())
        assert len(log.read_text().splitlines()) == 1


class TestCliSmoke:
    def test_nova_events_emit_runs_the_configured_command(self, tmp_path: Path) -> None:
        argv, out = _recorder(tmp_path)
        result = runner.invoke(
            app,
            ["events", "emit", "--type", "capsule.created", "--subject", "capsule:run-abc"],
            env={"NOVA_EVENTS_COMMAND": shlex.join(argv)},
        )
        assert result.exit_code == 0, result.output
        assert "Emitted capsule.created event" in result.output
        sent = _received(out)
        assert len(sent) == 1
        assert sent[0]["type"] == "capsule.created"
        assert sent[0]["subject"]["kind"] == "capsule"
        assert sent[0]["subject"]["ref"] == "run-abc"
        assert sent[0]["source"] == "nova events emit"

    def test_an_unparseable_command_alone_is_no_sink(self) -> None:
        result = runner.invoke(
            app,
            ["events", "emit", "--type", "capsule.created", "--subject", "capsule:run-abc"],
            env={"NOVA_EVENTS_COMMAND": "hook 'unclosed"},
        )
        assert result.exit_code == 1
        assert "no sink configured" in result.output
        assert "NOVA_EVENTS_COMMAND" in result.output

    def test_a_failing_command_keeps_emit_best_effort(self, tmp_path: Path) -> None:
        argv, counter = _failer(tmp_path, 4)
        result = runner.invoke(
            app,
            ["events", "emit", "--type", "capsule.created", "--subject", "capsule:run-abc"],
            env={
                "NOVA_EVENTS_COMMAND": shlex.join(argv),
                "NOVA_EVENTS_MAX_RETRIES": "0",
            },
        )
        assert result.exit_code == 0, result.output
        assert "best-effort" in result.output
        assert _runs(counter) == 1
