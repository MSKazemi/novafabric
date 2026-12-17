"""Tests for scripts/compose_services_smoke.py against a simulated Docker host.

The live run (the source stack's ``prod`` and ``age`` services started for real)
is ``compose-services.yml``. These tests pin the decisions the script makes: what
it refuses to touch, what it counts as a failure, that it tears down only its
own project, even after a failure, and that it never prints a secret.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


smoke = _load("compose_services_smoke")

GENERATED_ENV = {
    "NOVA_POSTGRES_PASSWORD": "pg-generated-0123456789abcdef",
    "NOVA_CLICKHOUSE_PASSWORD": "ch-generated-0123456789abcdef",
    "NOVA_AGE_PASSWORD": "age-generated-0123456789abcdef",
    "NOVA_NATS_PASSWORD": "nats-generated-0123456789abcdef0123456789abcdef",
}
_MARKER = re.compile(r"nova_smoke_[0-9a-f]{16}")


def _stack() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))


def _inspect(service: str, definition: dict[str, Any]) -> dict[str, Any]:
    """What ``docker inspect`` reports for a container started from *definition*."""
    ports: dict[str, list[dict[str, str]]] = {}
    for spec in definition.get("ports") or []:
        address, host, container = str(spec).rsplit(":", 2)
        ports[f"{container}/tcp"] = [{"HostIp": address, "HostPort": host}]
    networks = definition.get("networks") or ["default"]
    return {
        "Name": "/" + definition["container_name"],
        "State": {"Status": "running", "Health": {"Status": "healthy"}},
        "HostConfig": {
            "CapDrop": list(definition.get("cap_drop") or []),
            "CapAdd": [f"CAP_{c}" for c in definition.get("cap_add") or []],
            "SecurityOpt": list(definition.get("security_opt") or []),
            "Privileged": False,
            "ReadonlyRootfs": bool(definition.get("read_only")),
        },
        "NetworkSettings": {
            "Ports": ports,
            "Networks": {_stack()["networks"][n]["name"]: {} for n in networks},
        },
    }


class FakeHost:
    """A Docker host: records every command and answers it like the real stack."""

    def __init__(self) -> None:
        self.stack = _stack()
        self.calls: list[tuple[str, ...]] = []
        self.containers: list[str] = ["unrelated-container"]
        self.stopped: list[str] = []  # listed by `docker ps -a` only
        self.networks: list[str] = ["bridge", "host"]
        self.volumes: list[str] = ["unrelated_data"]
        self.inspect = {s: _inspect(s, self.stack["services"][s]) for s in smoke.SERVICES}
        self.internal = True
        self.stored: dict[str, str] = {}
        self.lose_on_down: set[str] = set()
        self.wrong_password: tuple[int, str, str] = (
            1,
            "",
            'psql: error: FATAL:  password authentication failed for user "nova"',
        )
        self.logs = "clickhouse  | Ready for connections.\n"
        self.up_rc = 0
        self.env_mode = 0o600
        self.closed_ports: set[int] = set()
        self.healthz = 200
        self.inspect_rc: dict[str, int] = {}
        self.generated_refused = False
        self.down_rc = 0
        self.jsz = {"config": {"store_dir": "/data/nats/jetstream"}}

    def compose_args(self, args: tuple[str, ...]) -> tuple[str, ...]:
        assert args[:4] == ("docker", "compose", "--project-name", smoke.PROJECT), args
        return args[args.index("age") + 1 :]

    def run(self, cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        args = tuple(cmd)
        self.calls.append(args)
        if args[1:2] == (str(smoke.BOOTSTRAP),):
            env = Path(args[3])
            env.write_text(
                "".join(f"{k}={v}\n" for k, v in GENERATED_ENV.items()), encoding="utf-8"
            )
            env.chmod(self.env_mode)
            return smoke.Result(0, "", "")
        if args[:2] == ("docker", "ps"):
            listed = self.containers + (self.stopped if "-a" in args else [])
            return smoke.Result(0, "\n".join(listed), "")
        if args[:3] == ("docker", "network", "ls"):
            return smoke.Result(0, "\n".join(self.networks), "")
        if args[:3] == ("docker", "volume", "ls"):
            return smoke.Result(0, "\n".join(self.volumes), "")
        if args[:3] == ("docker", "network", "inspect"):
            return smoke.Result(0, json.dumps([{"Name": args[3], "Internal": self.internal}]), "")
        if args[:2] == ("docker", "inspect"):
            assert args[2:4] == ("--type", "container") and len(args) == 5, args
            infos = [i for i in self.inspect.values() if i["Name"].lstrip("/") == args[4]]
            rc = self.inspect_rc.get(args[4], 0)
            return smoke.Result(rc, json.dumps(infos) if rc == 0 else "", "")
        sub = self.compose_args(args)
        if sub[0] == "config":
            return smoke.Result(0, json.dumps(self.stack), "")
        if sub[0] in ("pull", "ps"):
            return smoke.Result(0, "", "")
        if sub[0] == "up":
            return smoke.Result(self.up_rc, "", "" if self.up_rc == 0 else "kafka is unhealthy")
        if sub[0] == "rm":
            assert sub[1:4] == ("--stop", "--force", "--volumes"), sub
            for service in self.lose_on_down:
                self.stored.pop(service, None)
            return smoke.Result(0, "", "")
        if sub[0] == "down":
            return smoke.Result(self.down_rc, "", "" if self.down_rc == 0 else "volume in use")
        if sub[0] == "logs":
            return smoke.Result(0, self.logs, "")
        if sub[0] == "exec":
            return self.exec(sub[2], sub[-1])
        raise AssertionError(f"unexpected command {args}")

    def exec(self, service: str, script: str) -> Any:
        if smoke.WRONG_PASSWORD in script:
            return smoke.Result(*self.wrong_password)
        if "SELECT 1" in script:
            if self.generated_refused:
                return smoke.Result(2, "", "FATAL:  password authentication failed")
            return smoke.Result(0, "1\n", "")
        if (m := _MARKER.search(script)) is not None:
            self.stored[service] = m.group(0)
            return smoke.Result(0, "", "")
        return smoke.Result(0, self.stored.get(service, "") + "\n", "")

    def http(self, url: str) -> tuple[int, str]:
        if url.endswith("/healthz"):
            return self.healthz, '{"status":"ok"}'
        return 200, json.dumps(self.jsz)

    def probe(self, cport: str, port: int) -> str | None:
        assert cport in smoke.PROTOCOL_PROBES, cport
        return f"127.0.0.1:{port} did not answer" if port in self.closed_ports else None


def _smoke(host: FakeHost, tmp_path: Path, **kwargs: Any) -> tuple[Any, list[str]]:
    lines: list[str] = []
    s = smoke.Smoke(
        tmp_path / "work", run=host.run, probe=host.probe, http=host.http,
        out=lines.append, **kwargs,
    )  # fmt: skip
    return s, lines


def _compose_calls(host: FakeHost) -> list[tuple[str, ...]]:
    return [host.compose_args(c) for c in host.calls if c[:2] == ("docker", "compose")]


def _failed(lines: list[str]) -> list[str]:
    return [line.split()[1] for line in lines if line.startswith("FAIL")]


# ── the script's policy matches the Compose file it checks ─────────────────


def test_the_smoke_starts_every_service_except_the_one_other_jobs_build() -> None:
    services = _stack()["services"]
    assert set(smoke.SERVICES) == {s for s, d in services.items() if "build" not in d}


def test_the_writable_root_exception_is_the_compose_files() -> None:
    services = _stack()["services"]
    assert smoke.WRITABLE_ROOT == {s for s in smoke.SERVICES if not services[s].get("read_only")}


def test_the_capability_allowance_is_the_compose_files() -> None:
    services = _stack()["services"]
    for s in smoke.SERVICES:
        assert set(services[s].get("cap_add") or []) == set(smoke.CAP_ADD_ALLOWED.get(s, set())), s


def test_the_secrets_it_redacts_are_the_ones_bootstrap_generates() -> None:
    bootstrap = _load("compose_bootstrap")
    assert set(smoke.SECRET_NAMES) == set(bootstrap.REQUIRED_SECRETS)


# ── pure checks ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("service", smoke.SERVICES)
def test_the_stack_as_declared_passes_every_container_check(service: str) -> None:
    info = _inspect(service, _stack()["services"][service])
    assert smoke.hardening_findings(service, info) == []
    assert smoke.port_findings(service, info) == []
    assert smoke.health_problem(info) is None


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda h: h.update(CapDrop=[]), "does not drop every capability"),
        (lambda h: h.update(CapAdd=["CAP_NET_ADMIN"]), "beyond its allowance: NET_ADMIN"),
        (lambda h: h.update(SecurityOpt=[]), "without no-new-privileges"),
        (lambda h: h.update(Privileged=True), "runs privileged"),
        (lambda h: h.update(ReadonlyRootfs=False), "writable root filesystem"),
    ],
)
def test_each_lost_hardening_setting_is_a_finding(change: Any, expected: str) -> None:
    info = _inspect("nats", _stack()["services"]["nats"])
    change(info["HostConfig"])
    assert any(expected in f for f in smoke.hardening_findings("nats", info))


def test_kafka_alone_may_keep_a_writable_root() -> None:
    info = _inspect("kafka", _stack()["services"]["kafka"])
    assert info["HostConfig"]["ReadonlyRootfs"] is False
    assert smoke.hardening_findings("kafka", info) == []
    assert smoke.hardening_findings("pgbouncer", info) == ["has a writable root filesystem"]


@pytest.mark.parametrize("address", ["0.0.0.0", "", "::"])
def test_a_port_published_beyond_loopback_is_a_finding(address: str) -> None:
    info = _inspect("nats", _stack()["services"]["nats"])
    info["NetworkSettings"]["Ports"]["4222/tcp"] = [{"HostIp": address, "HostPort": "4222"}]
    assert smoke.port_findings("nats", info) == [
        f"4222/tcp is published on {address or 'every address'}:4222, not 127.0.0.1"
    ]


def test_postgres_may_not_publish_even_on_loopback() -> None:
    info = _inspect("postgres", _stack()["services"]["postgres"])
    info["NetworkSettings"]["Ports"]["5432/tcp"] = [{"HostIp": "127.0.0.1", "HostPort": "5432"}]
    assert smoke.port_findings("postgres", info) != []


def test_a_secret_or_a_permission_error_in_the_logs_is_a_finding() -> None:
    logs = (
        f"pgbouncer | password={GENERATED_ENV['NOVA_POSTGRES_PASSWORD']}\n"
        "janusgraph | cp: can't create '/etc/x': Read-only file system\n"
    )
    found = smoke.log_findings(logs, GENERATED_ENV)
    assert "NOVA_POSTGRES_PASSWORD appears in the logs" in found
    assert any("Read-only file system" in f for f in found)
    assert smoke.log_findings("all good\n", GENERATED_ENV) == []


# ── the run ────────────────────────────────────────────────────────────────


def test_a_healthy_stack_passes_and_is_torn_down(tmp_path: Path) -> None:
    host = FakeHost()
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 0, lines
    assert lines[-1] == "all checks passed"
    calls = _compose_calls(host)
    ups = [c for c in calls if c[0] == "up"]
    assert len(ups) == 2 and all(c[-len(smoke.SERVICES) :] == smoke.SERVICES for c in ups)
    assert all("--wait" in c for c in ups)
    restarts = [c for c in calls if c[0] in ("down", "rm")]
    assert restarts == [
        ("rm", "--stop", "--force", "--volumes", *smoke.SERVICES),
        ("down", "-v", "--remove-orphans"),
    ]
    # Every marker written before the restart was read back after it.
    assert {line.split()[1] for line in lines if line.endswith("still there")} == {
        f"{name}-again" for name, *_ in smoke.probes("x")
    }


def test_every_compose_command_names_the_smokes_own_project(tmp_path: Path) -> None:
    host = FakeHost()
    s, _ = _smoke(host, tmp_path)
    s.run_all()
    compose = [c for c in host.calls if c[:2] == ("docker", "compose")]
    assert compose and all(c[2:4] == ("--project-name", smoke.PROJECT) for c in compose)


@pytest.mark.parametrize(
    ("kind", "name"),
    [("containers", "novafabric-kafka"), ("networks", "novafabric-backend"),
     ("volumes", f"{smoke.PROJECT}_ch-data")],
)  # fmt: skip
def test_an_existing_stack_on_the_host_is_never_touched(
    tmp_path: Path, kind: str, name: str
) -> None:
    host = FakeHost()
    getattr(host, kind).append(name)
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["clean-host"]
    assert [c[0] for c in _compose_calls(host)] == ["config"]  # no pull, up or down


def test_a_service_that_never_turns_healthy_still_tears_the_project_down(tmp_path: Path) -> None:
    host = FakeHost()
    host.up_rc = 1
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert "up" in _failed(lines)
    assert _compose_calls(host)[-1] == ("down", "-v", "--remove-orphans")


def test_keep_leaves_the_stack_running(tmp_path: Path) -> None:
    host = FakeHost()
    s, lines = _smoke(host, tmp_path, keep=True)
    assert s.run_all() == 0
    assert ("down", "-v", "--remove-orphans") not in _compose_calls(host)
    assert any(line.startswith("kept:") for line in lines)


def test_data_lost_across_down_and_up_fails_that_store(tmp_path: Path) -> None:
    host = FakeHost()
    host.lose_on_down = {"clickhouse"}
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["clickhouse-data-again"]


def test_a_wrong_pgbouncer_password_that_is_accepted_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.wrong_password = (0, "1\n", "")
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["pgbouncer-auth"]


def test_a_wrong_password_refused_for_another_reason_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.wrong_password = (2, "", "psql: error: could not translate host name")
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["pgbouncer-auth"]


def test_a_secret_in_the_logs_fails_and_is_never_printed(tmp_path: Path) -> None:
    host = FakeHost()
    host.logs += f"pgbouncer | DB_PASSWORD={GENERATED_ENV['NOVA_POSTGRES_PASSWORD']}\n"
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["logs", "logs-again"]
    assert not any(v in line for v in GENERATED_ENV.values() for line in lines)


def test_a_runtime_hardening_gap_fails_that_service(tmp_path: Path) -> None:
    host = FakeHost()
    host.inspect["janusgraph"]["HostConfig"]["ReadonlyRootfs"] = False
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["janusgraph", "janusgraph-again"]


def test_a_published_port_that_refuses_connections_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.closed_ports = {9092}
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["kafka", "kafka-again"]


def test_a_backend_network_that_is_not_internal_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.internal = False
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["network", "network-again"]


def test_nats_without_its_file_store_on_the_volume_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.jsz = {"config": {"store_dir": "/tmp/nats"}}
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["nats-jetstream", "nats-jetstream-again"]


def test_an_env_file_readable_by_others_is_refused(tmp_path: Path) -> None:
    host = FakeHost()
    host.env_mode = 0o644
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["bootstrap"]
    assert _compose_calls(host) == []


def test_a_workdir_that_is_not_empty_is_refused(tmp_path: Path) -> None:
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "keep.txt").write_text("x")
    host = FakeHost()
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["workdir"]
    assert host.calls == []


def test_compose_runs_without_compose_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "novafabric")
    monkeypatch.setenv("COMPOSE_FILE", "/elsewhere/compose.yml")
    env = smoke._clean_env()
    assert not any(k.startswith("COMPOSE_") for k in env)
    assert "PATH" in env


_ALLOWED_SHELL_VARS = {"POSTGRES_PASSWORD", "CLICKHOUSE_PASSWORD"}


@pytest.mark.parametrize(
    ("name", "service", "write", "read"), smoke.probes("nova_smoke_0123456789abcdef")
)
def test_a_probe_expands_only_the_container_password(
    name: str, service: str, write: str, read: str
) -> None:
    """The container's shell expands ``$X`` in double quotes; only the password may expand."""
    for script in (write, read):
        assert set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", script)) <= _ALLOWED_SHELL_VARS


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX sh")
@pytest.mark.parametrize(
    ("name", "service", "write", "read"), smoke.probes("nova_smoke_0123456789abcdef")
)
def test_each_probe_reaches_its_client_as_intended(
    tmp_path: Path, name: str, service: str, write: str, read: str
) -> None:
    """Run each probe through ``sh -c`` with stub clients that record their argv."""
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "argv"
    stub = (
        f'#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done >> {log}\nprintf "\\n" >> {log}\n'
    )
    for tool in (
        "psql",
        "clickhouse-client",
        "kafka-console-producer.sh",
        "kafka-console-consumer.sh",
    ):
        (bin_dir / tool).write_text(stub)
        (bin_dir / tool).chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "POSTGRES_PASSWORD": "P1",
           "CLICKHOUSE_PASSWORD": "P2", "user": "EXPANDED"}  # fmt: skip
    for script in (write, read):
        log.write_text("")
        script = script.replace("/opt/kafka/bin/", f"{bin_dir}/")
        subprocess.run(["sh", "-c", script], env=env, check=True, timeout=30)
        calls = [c.split("\0")[:-1] for c in log.read_text().split("\n") if c]
        assert calls, script
        for argv in calls:
            assert not any("EXPANDED" in a or "$" in a for a in argv), argv
            for flag in ("-c", "--query"):  # each SQL text arrives as one argument
                if flag in argv:
                    sql = argv[argv.index(flag) + 1]
                    assert sql.count("'") % 2 == 0 and (
                        "SELECT" in sql or "CREATE" in sql or "LOAD" in sql
                    ), sql


def test_commands_run_with_stdin_closed(tmp_path: Path) -> None:
    """``clickhouse-client --query "INSERT ..."`` waits for data on an open stdin (a live hang)."""
    code = "import sys; print(repr(sys.stdin.read()))"
    r, w = os.pipe()  # an stdin that stays open, as a CI step's may
    saved = os.dup(0)
    try:
        os.dup2(r, 0)
        res = smoke.run_command([sys.executable, "-c", code], tmp_path, 10)
    finally:
        os.dup2(saved, 0)
        for fd in (r, w, saved):
            os.close(fd)
    assert (res.returncode, res.stdout.strip()) == (0, "''")


@pytest.mark.parametrize("signal_exc", [smoke.Interrupted("signal 15"), KeyboardInterrupt()])
def test_a_stopped_run_still_removes_its_project(tmp_path: Path, signal_exc: BaseException) -> None:
    host = FakeHost()
    real_run = host.run

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        if tuple(cmd[:2]) == ("docker", "compose") and "up" in cmd:
            raise signal_exc
        return real_run(cmd, cwd, timeout)

    s, lines = _smoke(host, tmp_path)
    s.run = run
    assert s.run_all() == 1
    assert _failed(lines) == ["interrupted"]
    assert _compose_calls(host)[-1] == ("down", "-v", "--remove-orphans")


def test_sigterm_becomes_an_interruption(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import signal

    seen: dict[str, Any] = {}
    monkeypatch.setattr(smoke.signal, "signal", lambda sig, fn: seen.update({sig: fn}))
    monkeypatch.setattr(smoke.Smoke, "run_all", lambda self: 0)
    assert smoke.main(["--workdir", str(tmp_path / "w")]) == 0
    with pytest.raises(smoke.Interrupted):
        seen[signal.SIGTERM](signal.SIGTERM, None)


def test_a_stopped_container_with_a_fixed_name_counts_as_present(tmp_path: Path) -> None:
    host = FakeHost()
    host.stopped = ["novafabric-postgres"]
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["clean-host"]


def test_postgres_joining_a_second_network_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.inspect["postgres"]["NetworkSettings"]["Networks"]["novafabric-net"] = {}
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["postgres", "postgres-again"]


def test_a_container_docker_cannot_inspect_fails_that_service_only(tmp_path: Path) -> None:
    host = FakeHost()
    host.inspect_rc = {"novafabric-nats": 1}
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["nats", "nats-again"]


def test_a_refused_generated_password_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.generated_refused = True
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["pgbouncer-auth"]


def test_a_failed_teardown_fails_the_run(tmp_path: Path) -> None:
    host = FakeHost()
    host.down_rc = 1
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["teardown"]


def test_an_unhealthy_nats_monitor_fails(tmp_path: Path) -> None:
    host = FakeHost()
    host.healthz = 503
    s, lines = _smoke(host, tmp_path)
    assert s.run_all() == 1
    assert _failed(lines) == ["nats-jetstream", "nats-jetstream-again"]


def test_exported_secrets_never_reach_compose(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in smoke.SECRET_NAMES:
        monkeypatch.setenv(name, "from-the-shell")
    assert not set(smoke.SECRET_NAMES) & set(smoke._clean_env())


def test_teardown_ignores_signals_and_restores_them(tmp_path: Path) -> None:
    import signal

    host = FakeHost()
    seen: list[Any] = []
    real_run = host.run

    def run(cmd: Sequence[str], cwd: Path, timeout: int) -> Any:
        if "down" in cmd:
            seen.append((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)))
        return real_run(cmd, cwd, timeout)

    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    s, _ = _smoke(host, tmp_path)
    s.run = run
    assert s.run_all() == 0
    assert seen == [(signal.SIG_IGN, signal.SIG_IGN)]
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


@pytest.mark.parametrize("cport", sorted(smoke.PROTOCOL_PROBES))
def test_every_published_port_has_a_protocol_probe_and_a_bare_accept_fails(cport: str) -> None:
    """Docker's proxy accepts and then closes: an empty reply must not pass any probe."""
    _send, check = smoke.PROTOCOL_PROBES[cport]
    assert check(b"") is False


def test_every_port_the_stack_publishes_has_a_probe() -> None:
    services = _stack()["services"]
    published = {
        f"{str(p).rsplit(':', 1)[1]}/tcp"
        for s in smoke.SERVICES
        for p in services[s].get("ports") or []
    }
    assert published == set(smoke.PROTOCOL_PROBES)


def test_a_protocol_probe_against_a_silent_listener_fails() -> None:
    """A listener that accepts and closes (what Docker's proxy does with no backend)."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def accept_and_close() -> None:
        conn, _ = srv.accept()
        conn.close()

    t = threading.Thread(target=accept_and_close, daemon=True)
    t.start()
    try:
        assert smoke.protocol_probe("6432/tcp", port) is not None
    finally:
        t.join(5)
        srv.close()
