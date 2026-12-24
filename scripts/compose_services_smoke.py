#!/usr/bin/env python3
"""Start the source Compose stack's optional services on this host and check them.

The ``prod`` and ``age`` profiles of ``deploy/docker/docker-compose.yml`` add
ClickHouse, NATS, Kafka, PgBouncer, JanusGraph and Apache AGE beside PostgreSQL.
Two of them once never started (Kafka refused its listener address, JanusGraph's
healthcheck called a tool its image lacks) and nothing noticed, because nothing
started them. This script does, under a project name of its own, and checks
what the hardening in the Compose file promises:

1. ``scripts/compose_bootstrap.py`` writes the secrets to a fresh ``.env``
   (mode 0600) in ``--workdir``; ``docker compose config`` renders the file;
2. the host holds none of the stack's fixed container names, its two network
   names or a volume of this project: the names are fixed in the Compose file,
   so the smoke would otherwise touch someone's deployment;
3. ``pull``, then ``up --wait`` of exactly those seven services. Not ``nova``:
   ``scripts/compose_nova_smoke.py`` builds and starts that one;
4. every container is running and healthy, drops every capability (adding back
   only its allowance), runs with ``no-new-privileges`` and unprivileged, has a
   read-only root (Kafka excepted: its image writes config beside files it
   ships), publishes ports only on 127.0.0.1 (PostgreSQL none at all, and only
   on the internal network), and each published port answers its service's
   protocol from the host (a bare connect would only reach Docker's proxy);
5. PgBouncer accepts the generated password and refuses a wrong one;
6. a marker is written to PostgreSQL through PgBouncer, to ClickHouse, to AGE
   (as a graph) and to Kafka (as a message); NATS reports JetStream with its
   file store on the volume;
7. the logs hold no secret and no permission or read-only filesystem error;
8. the containers are removed (named volumes kept) and ``up --wait`` runs
   again: step 4 holds and every marker is still there; the logs are checked
   again;
9. ``down -v`` of this project (unless ``--keep``), also after a failure, Ctrl-C
   or SIGTERM.

NATS streams and JanusGraph's store are not written: their images ship no
client, so only their health and reachability are checked.

Prints one ``PASS``/``FAIL`` line per check and exits 1 when any check fails.
Secret values are replaced in everything it prints. Every command runs without
``COMPOSE_*``, ``NOVA_*`` and ``NOVAFABRIC_*`` variables (Compose would prefer an
exported value to the generated ``.env``).

Standard library only. Usage::

    python3 scripts/compose_services_smoke.py --workdir /tmp/services-smoke [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import signal
import socket
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
BOOTSTRAP = REPO_ROOT / "scripts" / "compose_bootstrap.py"

#: A project of its own: its volumes never belong to an operator's stack.
PROJECT = "novafabric-services-smoke"
PROFILES = ("prod", "age")
SERVICES = ("postgres", "clickhouse", "nats", "kafka", "pgbouncer", "janusgraph", "age")
#: Services allowed a writable root: Kafka's image writes config beside files it ships.
WRITABLE_ROOT = frozenset({"kafka"})
_PG_CAPS = frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"})
#: The only capabilities a service may add back after dropping all of them.
CAP_ADD_ALLOWED: dict[str, frozenset[str]] = {
    "postgres": _PG_CAPS,
    "age": _PG_CAPS,
    "clickhouse": _PG_CAPS | {"KILL"},
}
#: Services that publish no port and join only the internal network.
INTERNAL_ONLY = frozenset({"postgres"})
INTERNAL_NETWORK = "backend"  # the Compose file's key for the internal network
SECRET_NAMES = (
    "NOVA_POSTGRES_PASSWORD",
    "NOVA_CLICKHOUSE_PASSWORD",
    "NOVA_AGE_PASSWORD",
    "NOVA_NATS_PASSWORD",
)
NATS_MONITOR = "http://127.0.0.1:8222"
KAFKA_TOPIC = "nova-services-smoke"
WRONG_PASSWORD = "wrong-password-for-the-services-smoke"

_LOG_ERRORS = re.compile(
    r"permission denied|read-only file system|operation not permitted|\bEACCES\b|\bEROFS\b",
    re.IGNORECASE,
)
_AUTH_REFUSED = re.compile(r"password authentication failed|SASL authentication failed", re.I)


class SmokeError(Exception):
    """A check failed in a way the remaining checks cannot recover from."""


class Interrupted(Exception):
    """SIGTERM (a cancelled CI job): stop, but still remove the project."""


def _on_sigterm(signum: int, _frame: object) -> NoReturn:
    raise Interrupted(f"signal {signum}")


_HELD = (signal.SIGINT, signal.SIGTERM)


def _hold_signals() -> dict[int, Any]:
    """Ignore SIGINT and SIGTERM; only the main thread may change handlers."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    return {sig: signal.signal(sig, signal.SIG_IGN) for sig in _HELD}


def _restore_signals(held: dict[int, Any]) -> None:
    for sig, handler in held.items():
        signal.signal(sig, handler)


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], Path, int], Result]


def _clean_env() -> dict[str, str]:
    """No ``COMPOSE_*`` and none of the stack's settings: Compose prefers a shell value to
    ``--env-file``, so an exported password would reach the containers while the smoke
    redacts and searches the logs for the generated one."""
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COMPOSE_", "NOVA_", "NOVAFABRIC_"))
    }


def run_command(cmd: Sequence[str], cwd: Path, timeout: int) -> Result:
    """Run *cmd* with stdin closed: ``clickhouse-client`` waits for INSERT data on an open one."""
    try:
        done = subprocess.run(
            list(cmd), cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env=_clean_env(), stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout} s")
    except FileNotFoundError as exc:
        return Result(127, "", str(exc))
    return Result(done.returncode, done.stdout, done.stderr)


#: ``(bytes sent, check on the reply)`` per container port. A bare connect proves
#: nothing: Docker's userland proxy accepts on the host port before it dials the
#: container, so each port is asked something only the real service answers.
_SSL_REQUEST = (8).to_bytes(4, "big") + (80877103).to_bytes(4, "big")
_WS_UPGRADE = (
    b"GET /gremlin HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
    b"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
    b"Sec-WebSocket-Version: 13\r\n\r\n"
)
_KAFKA_API_VERSIONS = (10).to_bytes(4, "big") + bytes.fromhex("0012 0000 00000001 ffff")
PROTOCOL_PROBES: dict[str, tuple[bytes, Callable[[bytes], bool]]] = {
    "4222/tcp": (b"", lambda r: r.startswith(b"INFO ")),  # NATS greets first
    "8222/tcp": (b"GET /healthz HTTP/1.0\r\n\r\n", lambda r: r.startswith(b"HTTP/1.")),
    # JanusGraph's Gremlin server answers a WebSocket upgrade only (plain HTTP hangs).
    "8182/tcp": (_WS_UPGRADE, lambda r: r.startswith(b"HTTP/1.1 101")),
    "6432/tcp": (_SSL_REQUEST, lambda r: r[:1] in (b"N", b"S")),  # PgBouncer
    "5432/tcp": (_SSL_REQUEST, lambda r: r[:1] in (b"N", b"S")),  # AGE (PostgreSQL)
    # ApiVersions v0, correlation id 1: the reply echoes the id after its length.
    "29092/tcp": (_KAFKA_API_VERSIONS, lambda r: r[4:8] == (1).to_bytes(4, "big")),
}


def protocol_probe(cport: str, port: int) -> str | None:
    """``None`` when the service behind 127.0.0.1:*port* answers its protocol."""
    probe = PROTOCOL_PROBES.get(cport)
    if probe is None:
        return f"no protocol probe for {cport}: add one to PROTOCOL_PROBES"
    send, check = probe
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.settimeout(10)
            if send:
                conn.sendall(send)
            reply = conn.recv(256)
    except OSError as exc:
        return f"127.0.0.1:{port} ({cport}): {exc}"
    if not check(reply):
        return f"127.0.0.1:{port} ({cport}) did not answer its protocol (got {reply[:16]!r})"
    return None


def http_get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - loopback only
            return resp.status, resp.read(1_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


# ── checks on `docker inspect` output (pure) ───────────────────────────────


def _cap(name: str) -> str:
    return name.upper().removeprefix("CAP_")


def _no_new_privileges(opt: str) -> bool:
    return opt.replace("=", ":") in ("no-new-privileges", "no-new-privileges:true")


def hardening_findings(service: str, info: dict[str, Any]) -> list[str]:
    """What the running container does not honour of the stack's hardening."""
    host = info.get("HostConfig") or {}
    found = []
    if "ALL" not in {_cap(c) for c in host.get("CapDrop") or []}:
        found.append("does not drop every capability")
    extra = {_cap(c) for c in host.get("CapAdd") or []} - CAP_ADD_ALLOWED.get(service, set())
    if extra:
        found.append(f"adds capabilities beyond its allowance: {', '.join(sorted(extra))}")
    if not any(_no_new_privileges(o) for o in host.get("SecurityOpt") or []):
        found.append("runs without no-new-privileges")
    if host.get("Privileged"):
        found.append("runs privileged")
    if service not in WRITABLE_ROOT and not host.get("ReadonlyRootfs"):
        found.append("has a writable root filesystem")
    return found


def published_ports(info: dict[str, Any]) -> list[tuple[str, str, int]]:
    """``(container port, host address, host port)`` of every published binding."""
    ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
    out = []
    for cport, bindings in sorted(ports.items()):
        for b in bindings or []:
            out.append((cport, b.get("HostIp") or "", int(b.get("HostPort") or 0)))
    return out


def port_findings(service: str, info: dict[str, Any]) -> list[str]:
    found = []
    for cport, address, hport in published_ports(info):
        shown = f"{address or 'every address'}:{hport}"
        if service in INTERNAL_ONLY:
            found.append(f"{cport} is published on {shown}; it must not be published at all")
        elif address != "127.0.0.1":
            found.append(f"{cport} is published on {shown}, not 127.0.0.1")
    return found


def health_problem(info: dict[str, Any]) -> str | None:
    state = info.get("State") or {}
    status = state.get("Status")
    health = (state.get("Health") or {}).get("Status")
    if status != "running" or health != "healthy":
        return f"is {status or 'missing'}, health {health or 'none'}"
    return None


def log_findings(logs: str, secret_values: dict[str, str]) -> list[str]:
    found = [f"{name} appears in the logs" for name, v in secret_values.items() if v and v in logs]
    errors = [line.strip() for line in logs.splitlines() if _LOG_ERRORS.search(line)]
    if errors:
        found.append(
            f"{len(errors)} permission or read-only error line(s), first: {errors[0][:240]}"
        )
    return found


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.lstrip().startswith("#"):
            values[key.strip()] = value.strip().strip("'\"")
    return values


# ── data probes: (service, script writing the marker, script printing it back) ──


def _pg_via_bouncer(sql: str, password: str = '"$POSTGRES_PASSWORD"') -> str:
    return (
        f"PGPASSWORD={password} psql -h pgbouncer -p 6432 -U nova -d nova "
        f'-v ON_ERROR_STOP=1 -qAt -c "{sql}"'
    )


def _clickhouse(sql: str) -> str:
    return (
        'clickhouse-client --user nova --password "$CLICKHOUSE_PASSWORD" '
        f'--multiquery --query "{sql}"'
    )


def _age(*sql: str) -> str:
    return "psql -U nova -d nova_lineage -v ON_ERROR_STOP=1 -qAt " + " ".join(
        f"-c {shlex.quote(s)}" for s in sql
    )


_KAFKA = (
    "/opt/kafka/bin/kafka-console-{tool}.sh --bootstrap-server localhost:9092 --topic "
    + KAFKA_TOPIC
)


def probes(marker: str) -> list[tuple[str, str, str, str]]:
    """``(name, service, write script, read script)``; a read never names the marker."""
    return [
        ("postgres-data", "postgres",
         _pg_via_bouncer("CREATE TABLE IF NOT EXISTS nova_services_smoke (marker text); "
                         f"INSERT INTO nova_services_smoke VALUES ('{marker}')"),
         _pg_via_bouncer("SELECT marker FROM nova_services_smoke")),
        ("clickhouse-data", "clickhouse",
         _clickhouse("CREATE TABLE IF NOT EXISTS nova.services_smoke (marker String) "
                     "ENGINE = MergeTree ORDER BY marker; "
                     f"INSERT INTO nova.services_smoke VALUES ('{marker}')"),
         _clickhouse("SELECT marker FROM nova.services_smoke")),
        ("age-graph", "age",
         _age("CREATE EXTENSION IF NOT EXISTS age", "LOAD 'age'",
              f"SELECT ag_catalog.create_graph('{marker}')"),
         _age("SELECT name FROM ag_catalog.ag_graph WHERE name LIKE 'nova_smoke_%'")),
        ("kafka-message", "kafka",
         f"printf '%s\\n' {marker} | {_KAFKA.format(tool='producer')}",
         f"{_KAFKA.format(tool='consumer')} --from-beginning --max-messages 1 --timeout-ms 60000"),
    ]  # fmt: skip


# ── the smoke ──────────────────────────────────────────────────────────────


@dataclass
class Smoke:
    workdir: Path
    run: Runner = run_command
    probe: Callable[[str, int], str | None] = protocol_probe
    http: Callable[[str], tuple[int, str]] = http_get
    keep: bool = False
    wait_timeout: int = 420
    out: Callable[[str], None] = print
    marker: str = field(default_factory=lambda: "nova_smoke_" + secrets.token_hex(8))
    failures: list[str] = field(default_factory=list)
    secret_values: dict[str, str] = field(default_factory=dict)
    containers: dict[str, str] = field(default_factory=dict)  # service -> container name
    networks: dict[str, str] = field(default_factory=dict)  # compose key -> network name
    written: list[str] = field(default_factory=list)
    started: bool = False
    project: str = PROJECT
    profiles: tuple[str, ...] = PROFILES
    services: tuple[str, ...] = SERVICES

    # --- reporting -------------------------------------------------------------

    def redact(self, text: str) -> str:
        for value in self.secret_values.values():
            if value:
                text = text.replace(value, "<redacted>")
        return text

    def ok(self, name: str, detail: str) -> None:
        self.out(f"PASS  {name:<22} {self.redact(detail)}")

    def fail(self, name: str, detail: str) -> None:
        self.failures.append(name)
        self.out(f"FAIL  {name:<22} {self.redact(detail)}")

    def fatal(self, name: str, detail: str) -> NoReturn:
        self.fail(name, detail)
        raise SmokeError(name)

    # --- commands --------------------------------------------------------------

    @property
    def env_file(self) -> Path:
        return self.workdir / ".env"

    def compose_command(self) -> list[str]:
        cmd = ["docker", "compose", "--project-name", self.project, "--file", str(COMPOSE_FILE),
               "--env-file", str(self.env_file)]  # fmt: skip
        for profile in self.profiles:
            cmd += ["--profile", profile]
        return cmd

    def compose(self, *args: str, timeout: int = 180) -> Result:
        return self.run([*self.compose_command(), *args], self.workdir, timeout)

    def must(self, name: str, *args: str, timeout: int = 180) -> Result:
        res = self.compose(*args, timeout=timeout)
        if res.returncode != 0:
            tail = " | ".join((res.stderr or res.stdout).strip().splitlines()[-5:])
            self.fatal(name, f"docker compose {args[0]} exited {res.returncode}: {tail}")
        return res

    def exec(self, service: str, script: str) -> Result:
        return self.compose("exec", "-T", service, "sh", "-c", script, timeout=150)

    # --- steps -----------------------------------------------------------------

    def bootstrap(self) -> None:
        if self.workdir.exists() and any(self.workdir.iterdir()):
            self.fatal("workdir", f"{self.workdir} is not empty")
        self.workdir.mkdir(parents=True, exist_ok=True)
        res = self.run([sys.executable, str(BOOTSTRAP), "--env-file", str(self.env_file)],
                       self.workdir, 60)  # fmt: skip
        if res.returncode != 0 or not self.env_file.is_file():
            self.fatal(
                "bootstrap", f"compose_bootstrap.py exited {res.returncode}: {res.stderr.strip()}"
            )
        values = read_env(self.env_file)
        self.secret_values = {n: values.get(n, "") for n in SECRET_NAMES}
        missing = [n for n, v in self.secret_values.items() if not v]
        if missing:
            self.fatal("bootstrap", f".env lacks {', '.join(missing)}")
        mode = stat.S_IMODE(self.env_file.stat().st_mode)
        if mode != 0o600:
            self.fatal("bootstrap", f".env has mode {mode:o}, not 600")
        self.ok("bootstrap", f"{len(SECRET_NAMES)} secrets generated, .env mode 600")

    def config(self) -> None:
        res = self.must("config", "config", "--format", "json")
        try:
            rendered = json.loads(res.stdout)
        except json.JSONDecodeError as exc:
            self.fatal("config", f"docker compose config is not JSON: {exc}")
        services = rendered.get("services") or {}
        missing = [s for s in self.services if s not in services]
        if missing:
            self.fatal("config", f"the Compose file has no {', '.join(missing)} service")
        self.containers = {s: services[s].get("container_name") or "" for s in self.services}
        if not all(self.containers.values()):
            self.fatal("config", "every service is expected to fix its container_name")
        self.networks = {
            k: (v or {}).get("name") or k for k, v in (rendered.get("networks") or {}).items()
        }
        if INTERNAL_NETWORK not in self.networks:
            self.fatal("config", f"the Compose file has no '{INTERNAL_NETWORK}' network")
        profiles = ", ".join(self.profiles) or "none"
        self.ok("config", f"{len(self.services)} services, profiles {profiles}")

    def refuse_existing(self) -> None:
        def names(*cmd: str) -> set[str]:
            res = self.run(["docker", *cmd], self.workdir, 60)
            if res.returncode != 0:
                self.fatal("clean-host", f"docker {' '.join(cmd[:2])} exited {res.returncode}")
            return set(res.stdout.split())

        found = names("ps", "-a", "--format", "{{.Names}}") & set(self.containers.values())
        found |= names("network", "ls", "--format", "{{.Name}}") & set(self.networks.values())
        volumes = names("volume", "ls", "--format", "{{.Name}}")
        found |= {v for v in volumes if v.startswith(f"{self.project}_")}
        if found:
            self.fatal(
                "clean-host",
                f"already on this host: {', '.join(sorted(found))}; the Compose "
                "file fixes these names, so this smoke runs only on a host without them",
            )
        self.ok("clean-host", "none of the stack's containers, networks or volumes exist here")

    def up(self, name: str) -> None:
        self.started = True
        res = self.compose("up", "-d", "--wait", "--wait-timeout", str(self.wait_timeout),
                           *self.services, timeout=self.wait_timeout + 120)  # fmt: skip
        if res.returncode != 0:
            self.show_state()
            tail = " | ".join((res.stderr or res.stdout).strip().splitlines()[-3:])
            self.fatal(name, f"up --wait exited {res.returncode}: {tail}")
        self.ok(name, f"{len(self.services)} services up and healthy")

    def show_state(self) -> None:
        ps = self.compose("ps", "-a", "--format", "{{.Service}} {{.Status}}")
        logs = self.compose("logs", "--no-color", "--tail", "20", *self.services)
        self.out(self.redact(ps.stdout + logs.stdout)[-6000:])

    def inspect(self, label: str) -> None:
        backend = self.networks[INTERNAL_NETWORK]
        for service, container in self.containers.items():
            res = self.run(["docker", "inspect", "--type", "container", container],
                           self.workdir, 60)  # fmt: skip
            try:
                info = json.loads(res.stdout)[0] if res.returncode == 0 else None
            except (json.JSONDecodeError, IndexError, TypeError):
                info = None
            if not isinstance(info, dict):
                self.fail(f"{service}{label}", f"docker inspect {container} exited "
                          f"{res.returncode} or returned no container")  # fmt: skip
                continue
            problems = []
            if (problem := health_problem(info)) is not None:
                problems.append(problem)
            problems += hardening_findings(service, info)
            problems += port_findings(service, info)
            if service in INTERNAL_ONLY:
                joined = set(((info.get("NetworkSettings") or {}).get("Networks") or {}))
                if joined != {backend}:
                    problems.append(f"joins {sorted(joined)}, not only {backend}")
            for cport, _address, hport in published_ports(info):
                if (problem := self.probe(cport, hport)) is not None:
                    problems.append(problem)
            if problems:
                self.fail(f"{service}{label}", "; ".join(problems))
            else:
                self.ok(f"{service}{label}", "healthy, hardened, loopback-only")
        net = self.run(["docker", "network", "inspect", backend], self.workdir, 60)
        try:
            nets = json.loads(net.stdout) if net.returncode == 0 else []
        except json.JSONDecodeError:
            nets = []
        if nets and all(isinstance(n, dict) and n.get("Internal") is True for n in nets):
            self.ok(f"network{label}", f"{backend} is internal")
        else:
            self.fail(f"network{label}", f"{backend} is not an internal network")

    def nats(self, label: str) -> None:
        status, _ = self.http(f"{NATS_MONITOR}/healthz")
        jstatus, body = self.http(f"{NATS_MONITOR}/jsz")
        try:
            store = (
                (json.loads(body).get("config") or {}).get("store_dir", "")
                if jstatus == 200
                else ""
            )
        except json.JSONDecodeError:
            store = ""
        if status == 200 and str(store).startswith("/data/nats"):
            self.ok(f"nats-jetstream{label}", f"healthy, JetStream file store {store}")
        else:
            self.fail(
                f"nats-jetstream{label}", f"/healthz {status}, /jsz {jstatus}, store_dir {store!r}"
            )

    def pgbouncer_auth(self) -> None:
        res = self.exec("postgres", _pg_via_bouncer("SELECT 1"))
        if res.returncode != 0 or res.stdout.strip() != "1":
            self.fail(
                "pgbouncer-auth", f"the generated password was refused: {res.stderr.strip()[-200:]}"
            )
            return
        bad = self.exec("postgres", _pg_via_bouncer("SELECT 1", password=WRONG_PASSWORD))
        if bad.returncode == 0:
            self.fail("pgbouncer-auth", "a wrong password was accepted")
        elif not _AUTH_REFUSED.search(bad.stderr):
            self.fail(
                "pgbouncer-auth",
                f"a wrong password failed for another reason: {bad.stderr.strip()[-200:]}",
            )
        else:
            self.ok("pgbouncer-auth", "the generated password works, a wrong one is refused")

    def write_markers(self) -> None:
        for name, service, write, read in probes(self.marker):
            res = self.exec(service, write)
            back = self.exec(service, read) if res.returncode == 0 else res
            if res.returncode == 0 and self.marker in back.stdout:
                self.written.append(name)
                self.ok(name, "written and read back")
            else:
                why = (res if res.returncode != 0 else back).stderr.strip()[-240:]
                self.fail(name, f"exited {res.returncode}/{back.returncode}: {why}")

    def read_markers(self, label: str) -> None:
        for name, service, _write, read in probes(self.marker):
            if name not in self.written:
                continue
            res = self.exec(service, read)
            if res.returncode == 0 and self.marker in res.stdout:
                self.ok(f"{name}{label}", "still there")
            else:
                self.fail(
                    f"{name}{label}", f"lost (exit {res.returncode}): {res.stderr.strip()[-200:]}"
                )

    def logs(self, label: str) -> None:
        res = self.compose("logs", "--no-color", *self.services, timeout=120)
        found = log_findings(res.stdout + res.stderr, self.secret_values)
        if res.returncode != 0:
            found.append(f"docker compose logs exited {res.returncode}")
        if found:
            self.fail(f"logs{label}", "; ".join(found))
        else:
            self.ok(f"logs{label}", "no secret, no permission or read-only error")

    def teardown(self) -> None:
        if not self.started:
            return
        if self.keep:
            self.out(
                f"kept: project {self.project}; remove it with "
                f"{shlex.join(self.compose_command())} down -v"
            )
            return
        # A cancelled CI job sends SIGINT, then SIGTERM: neither may cut the cleanup short.
        held = _hold_signals()
        try:
            res = self.compose("down", "-v", "--remove-orphans", timeout=300)
        finally:
            _restore_signals(held)
        if res.returncode == 0:
            self.ok("teardown", f"project {self.project} and its volumes removed")
        else:
            self.fail("teardown", f"down -v exited {res.returncode}: {res.stderr.strip()[-200:]}")

    def steps(self) -> None:
        self.bootstrap()
        self.config()
        self.refuse_existing()
        self.must("pull", "pull", "--quiet", *self.services, timeout=900)
        self.ok("pull", "images pulled")
        self.up("up")
        self.inspect("")
        self.nats("")
        self.pgbouncer_auth()
        self.write_markers()
        self.logs("")
        # Not `down`: `rm --volumes` also removes the anonymous volumes Kafka's image
        # declares, which a later `down -v` no longer sees; named volumes stay.
        self.must("restart", "rm", "--stop", "--force", "--volumes", *self.services, timeout=300)
        self.up("up-again")
        self.inspect("-again")
        self.nats("-again")
        self.read_markers("-again")
        self.logs("-again")

    def run_all(self) -> int:
        try:
            self.steps()
        except SmokeError:
            pass
        except (Interrupted, KeyboardInterrupt) as exc:
            self.fail("interrupted", f"stopped by {exc or 'Ctrl-C'}; removing the project")
        finally:
            self.teardown()
        verdict = f"{len(self.failures)} check(s) failed: {', '.join(self.failures)}"
        self.out(verdict if self.failures else "all checks passed")
        return 1 if self.failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--workdir", required=True, type=Path, help="an empty or new directory")
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--wait-timeout", type=int, default=420, help="seconds for up --wait")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _on_sigterm)
    return Smoke(args.workdir.resolve(), keep=args.keep, wait_timeout=args.wait_timeout).run_all()


if __name__ == "__main__":
    raise SystemExit(main())
