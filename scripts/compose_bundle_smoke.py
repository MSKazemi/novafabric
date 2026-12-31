#!/usr/bin/env python3
"""Deploy a Compose release bundle on this host and check it end to end.

Runs the install steps of the bundle's README against the archive as shipped,
then checks what an operator relies on:

1. unpack the archive (no links, no paths outside one top directory) and
   verify ``SHA256SUMS``;
2. write ``.env`` with a random password (mode 0600) and the data directory;
3. run the bundle's ``compose_preflight.py`` and ``docker compose config``;
4. ``docker compose pull`` and ``up --wait``;
5. the only published port is the dashboard's, on 127.0.0.1; ``/livez`` and
   ``/readyz`` answer; ``/api/runs`` refuses no token and a wrong token and
   accepts the token from ``/data/nova/.serve-token``;
6. no startup error (a read-only filesystem, permission or disk-full error, a
   component that failed to mount, a traceback) and neither the token nor the password appears in
   ``docker compose logs``
   (checked again after each restart). Releases up to 0.110.0 print the
   dashboard URL with its token when stdout is not a terminal, so for them a
   token in the logs is a ``WARN``; from the next release on it fails;
7. evidence: ``nova seal init``, ``nova capture`` of a one-line program,
   ``nova verify`` of the capsule, and the run listed by ``/api/runs`` within
   ``LIST_WAIT_SECONDS`` (the server indexes new runs in the background);
8. ``docker compose restart``, then ``down`` and ``up`` again: each time the
   token, the sealed capsule and a row written to PostgreSQL are still there;
9. ``docker compose down -v`` (unless ``--keep``).

With ``--upgrade-from OLD_BUNDLE`` it follows the README's upgrade and
roll-back sections instead: steps 1-7 with the old bundle (a startup error
there is a ``WARN``: it belongs to the release being replaced), the README's
``pg_dump`` backup, then the new bundle unpacked next to it with the old
``.env`` copied in (mode 0600) and its preflight run while the old stack still
holds the port (only ``port:`` checks may fail), ``down`` in the old directory
and ``pull`` + ``up`` in the new one. The token, the old capsule and the
PostgreSQL row must survive, and the new release must capture and verify.
Finally it rolls back (``down`` in the new directory, ``up`` in the old one).
It then runs the README's restore verbatim: a dump of the current database, a
fresh PostgreSQL volume, the two roles the migrations create, and a
single-transaction ``pg_restore`` of the backup. When the old release does not
start on the schema the new one left (a ``WARN``: the README says this can
happen), the restore is what brings it back; when it does start, it is checked
as it is first and the restore runs after that, so every run proves the
restore. A table written after the backup must be gone afterwards: a database
that was never replaced still has it. The token, the capsule and the row must
be there again, the old release must capture and verify, and its logs may hold
no startup error it did not already log before the upgrade.

It refuses to start when a Compose project called ``novafabric`` or one of its
volumes already exists, because the bundle fixes that project name and the
last step deletes the volumes, and it refuses a ``--workdir`` that is not
empty. Every command runs without ``COMPOSE_*`` environment variables, so an
exported ``COMPOSE_PROJECT_NAME`` or ``COMPOSE_FILE`` cannot point it at
another deployment. Run it on a host that holds no NovaFabric deployment,
such as a CI runner.

Prints one ``PASS``/``WARN``/``FAIL`` line per check and exits 1 when any check
fails.
Secrets are never printed: logs shown after a failure have the token and the
password replaced.

Standard library only. Usage::

    python3 scripts/compose_bundle_smoke.py dist/novafabric-compose-0.110.0.tar.gz \\
        --workdir /tmp/smoke [--sudo-chown] [--keep]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

PROJECT = "novafabric"
VOLUMES = (f"{PROJECT}_pg-data", f"{PROJECT}_kuzu-data")
PORT = 4321
CONTAINER_UID = 1000
TOKEN_PATH = "/data/nova/.serve-token"
CAPSULE_DIR = "/data/capsules"
_RUN_ID_RE = re.compile(r"run_id=([0-9A-Z]{26})")
_MARKER_TABLE = "nova_bundle_smoke_marker"
_LATER_TABLE = _MARKER_TABLE + "_later"
#: Files the README has the operator add to a bundle directory (not part of the bundle).
_OPERATOR_FILES = frozenset({".env", "pre-upgrade.dump", "post-upgrade.dump"})
#: The bundle README's backup and restore commands, verbatim (a test keeps them equal).
_BACKUP_COMMAND = (
    "(umask 077; docker compose exec -T postgres sh -c "
    "'pg_dump -U \"$POSTGRES_USER\" --format=custom \"$POSTGRES_DB\"' > pre-upgrade.dump)"
)
#: Kept before the volume holding it is deleted, so a roll-back can be undone.
_SAVE_COMMAND = (
    "(umask 077; docker compose exec -T postgres sh -c "
    "'pg_dump -U \"$POSTGRES_USER\" --format=custom \"$POSTGRES_DB\"' > post-upgrade.dump)"
)
#: A fresh volume first runs a socket-only server to initialise itself; a healthcheck
#: over the socket (bundles up to 0.110.0) can pass on it, so wait for TCP.
_WAIT_COMMAND = (
    "docker compose exec -T postgres sh -c "
    "'until pg_isready -q -h 127.0.0.1 -U \"$POSTGRES_USER\"; do sleep 1; done'"
)
#: Roles live outside any one database, so pg_dump never holds them; the migrations
#: create these two, and the dump's grants and policies name them.
_ROLES_COMMAND = (
    "docker compose exec -T postgres psql --username=nova --dbname=nova --set=ON_ERROR_STOP=1 "
    "--command='CREATE ROLE novafabric_app NOLOGIN NOBYPASSRLS' "
    "--command='CREATE ROLE novafabric_migrator NOLOGIN BYPASSRLS'"
)
_RESTORE_COMMAND = (
    "docker compose exec -T postgres sh -c "
    "'pg_restore -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\" --no-owner --single-transaction"
    " --exit-on-error' < pre-upgrade.dump"
)
#: The last release whose `nova serve` printed its token where stdout is not a
#: terminal (fixed after 0.110.0): a token in its logs is a WARN, not a FAIL.
_TOKEN_LOGGED_UNTIL = (0, 110, 0)
#: Log lines that mean a component did not start, though the healthcheck passed
#: (a hardened, read-only root filesystem once broke the TV-5 view this way).
_STARTUP_ERRORS = (
    "Read-only file system",
    "Permission denied",
    "No space left on device",
    "failed to mount",
    "Traceback (most recent call last)",
)
#: How long GET /api/runs may take to list a new capture. Once the runs index holds a
#: run, the list is read from it alone, and ``nova serve`` adds a capsule to it in a
#: background pass every 2 s; the margin is for a loaded CI host.
LIST_WAIT_SECONDS = 30


def _version_key(version: str) -> tuple[int, ...]:
    """``0.110.0`` -> ``(0, 110, 0)``; anything unparsable sorts first."""
    try:
        return tuple(int(x) for x in version.split(".")[:3])
    except ValueError:
        return (-1,)


class SmokeError(Exception):
    """A check failed; the remaining checks depend on it."""


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], Path, int], Result]
Http = Callable[[str, "str | None"], "tuple[int, str]"]


def run_command(cmd: Sequence[str], cwd: Path, timeout: int) -> Result:
    # COMPOSE_PROJECT_NAME / COMPOSE_FILE would override the bundle's own `name:`
    # and compose.yaml, and send `down -v` to another deployment.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    try:
        proc = subprocess.run(
            list(cmd), cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout} s")
    except FileNotFoundError as exc:
        return Result(127, "", str(exc))
    return Result(proc.returncode, proc.stdout, proc.stderr)


def http_get(url: str, token: str | None) -> tuple[int, str]:
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - loopback
            return response.status, response.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


@dataclass
class Smoke:
    bundle: Path
    workdir: Path
    run: Runner = run_command
    http: Http = http_get
    sudo_chown: bool = False
    keep: bool = False
    wait_timeout: int = 300
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    out: Callable[[str], None] = print
    failures: list[str] = field(default_factory=list)
    secrets_seen: list[str] = field(default_factory=list)
    top: Path | None = None
    version: str = ""
    upgrade_from: Path | None = None
    #: True while the stack runs the release being upgraded from.
    legacy: bool = False
    #: Startup error lines the old release logged before the upgrade (its own defects).
    baseline_errors: set[str] = field(default_factory=set)
    baseline_taken: bool = False

    # --- reporting -------------------------------------------------------------

    def ok(self, name: str, detail: str) -> None:
        self.out(f"PASS  {name:<16} {detail}")

    def warn(self, name: str, detail: str) -> None:
        self.out(f"WARN  {name:<16} {self.redact(detail)}")

    def fail(self, name: str, detail: str) -> None:
        self.failures.append(name)
        self.out(f"FAIL  {name:<16} {self.redact(detail)}")

    def fatal(self, name: str, detail: str) -> NoReturn:
        self.fail(name, detail)
        raise SmokeError(name)

    def redact(self, text: str) -> str:
        for value in self.secrets_seen:
            if value:
                text = text.replace(value, "<redacted>")
                # A wrapped banner splits a value once: redact both ends too.
                if len(value) >= 24:
                    text = text.replace(value[:12], "<redacted>")
                    text = text.replace(value[-12:], "<redacted>")
        return text

    # --- helpers ---------------------------------------------------------------

    @property
    def dir(self) -> Path:
        assert self.top is not None
        return self.top

    def compose(self, *args: str, timeout: int = 120) -> Result:
        return self.run(["docker", "compose", *args], self.dir, timeout)

    def must(self, name: str, *args: str, timeout: int = 120) -> Result:
        res = self.compose(*args, timeout=timeout)
        if res.returncode != 0:
            tail = (res.stderr or res.stdout).strip().splitlines()[-5:]
            self.fatal(name, f"docker compose {' '.join(args)} exited {res.returncode}: "
                       + " | ".join(tail))
        return res

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{PORT}{path}"

    # --- steps -----------------------------------------------------------------

    def refuse_existing_project(self) -> None:
        res = self.run(
            ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}",
             "--format", "{{.Names}}"],
            self.workdir, 60,
        )
        if res.returncode != 0:
            self.fatal("clean-host", f"docker ps exited {res.returncode}: {res.stderr.strip()}")
        vols = self.run(["docker", "volume", "ls", "--format", "{{.Name}}"], self.workdir, 60)
        if vols.returncode != 0:
            self.fatal("clean-host", f"docker volume ls exited {vols.returncode}")
        found = sorted(set(res.stdout.split()) | (set(vols.stdout.split()) & set(VOLUMES)))
        if found:
            self.fatal(
                "clean-host",
                f"a '{PROJECT}' deployment already exists here ({', '.join(found)}); "
                "this smoke deletes its volumes at the end, so it runs only on a clean host",
            )
        self.ok("clean-host", f"no '{PROJECT}' containers or volumes on this host")

    def unpack(self, bundle: Path | None = None, name: str = "unpack") -> None:
        """Unpack ``bundle`` (default: the bundle under test) and make it current."""
        bundle = bundle or self.bundle
        top = ""
        if self.top is None and any(self.workdir.iterdir()):
            self.fatal(name, f"{self.workdir} is not empty")
        try:
            with tarfile.open(bundle, "r:gz") as tar:
                members = tar.getmembers()
                tops = {m.name.split("/", 1)[0] for m in members}
                if len(tops) != 1:
                    self.fatal(name, f"expected one top directory, found {sorted(tops)}")
                top = tops.pop()
                if not top.startswith("novafabric-compose-"):
                    self.fatal(name, f"unexpected top directory {top!r}")
                if (self.workdir / top).exists():
                    self.fatal(name, f"{top}/ is already unpacked here: the old and the new "
                               "bundle must be different versions")
                for m in members:
                    if not (m.isfile() or m.isdir()) or ".." in Path(m.name).parts:
                        self.fatal(name, f"refusing member {m.name!r}")
                tar.extractall(self.workdir, filter="data")
        except (OSError, tarfile.TarError) as exc:
            self.fatal(name, str(exc))
        self.top = self.workdir / top
        self.version = top.removeprefix("novafabric-compose-")
        self.ok(name, f"{bundle.name} -> {top}/")

    def sums(self, label: str = "sha256sums") -> None:
        sums = self.dir / "SHA256SUMS"
        if not sums.is_file():
            self.fatal(label, "SHA256SUMS is missing")
        names = []
        for line in sums.read_text(encoding="utf-8").splitlines():
            digest, sep, name = line.partition("  ")
            if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or "/" in name:
                self.fatal(label, f"malformed SHA256SUMS line {line[:80]!r}")
            path = self.dir / name
            if not path.is_file():
                self.fatal(label, f"{name}: listed but missing")
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                self.fatal(label, f"{name}: checksum does not match")
            names.append(name)
        files = {p.name for p in self.dir.iterdir() if p.is_file()} - {"SHA256SUMS"}
        files -= _OPERATOR_FILES
        if not names or set(names) != files:
            self.fatal(label, f"SHA256SUMS does not list exactly the bundle's files "
                       f"(unlisted: {sorted(files - set(names))})")
        meta = json.loads((self.dir / "bundle.json").read_text(encoding="utf-8"))
        if meta.get("version") != self.version:
            self.fatal(label, f"bundle.json version {meta.get('version')!r} "
                       f"is not the directory's {self.version!r}")
        self.ok(label, f"{len(names)} files OK, version {self.version}")

    def env(self) -> Path:
        data = self.workdir / "data"
        password = secrets.token_hex(32)
        self.secrets_seen.append(password)
        fd = os.open(self.dir / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"NOVA_POSTGRES_PASSWORD={password}\nNOVA_DATA_DIR={data}\n")
        for sub in ("capsules", "nova"):
            (data / sub).mkdir(parents=True, exist_ok=True)
        if self.sudo_chown and os.getuid() != CONTAINER_UID:
            res = self.run(["sudo", "chown", "-R", f"{CONTAINER_UID}:{CONTAINER_UID}", str(data)],
                           self.workdir, 60)
            if res.returncode != 0:
                self.fatal("env", f"sudo chown exited {res.returncode}: {res.stderr.strip()}")
        self.ok("env", f".env written (mode 0600), data in {data}")
        return data

    def preflight(self, name: str = "preflight", port_in_use: bool = False) -> None:
        """Run the bundle's preflight; ``port_in_use`` tolerates FAILs of ``port:`` checks.

        The README runs the new bundle's preflight while the old stack still holds the
        dashboard port, and tells the operator to expect exactly that failure.
        """
        res = self.run([sys.executable, "-I", "compose_preflight.py", "--compose-file",
                        "compose.yaml"], self.dir, 120)
        bad = [ln for ln in res.stdout.splitlines() if ln.startswith("FAIL")]
        if port_in_use:
            bad = [ln for ln in bad if not (ln.split()[1:2] or [""])[0].startswith("port:")]
        if res.returncode != 0 and (bad or not port_in_use):
            self.fatal(name, f"exited {res.returncode}: " + " | ".join(bad[:5]))
        summary = next((ln.strip() for ln in res.stdout.splitlines() if " pass," in ln), "")
        note = " (the port check fails while the old stack runs, as the README says)" \
            if port_in_use and res.returncode != 0 else ""
        self.ok(name, (summary or f"exit {res.returncode}") + note)
        self.must(f"{name}-config", "config", "--quiet")
        self.ok(f"{name}-config", "docker compose config --quiet")

    def start(self, name: str) -> None:
        self.must(name, "up", "-d", "--wait", "--wait-timeout", str(self.wait_timeout),
                  timeout=self.wait_timeout + 60)
        self.ok(name, "services healthy")

    def port(self) -> None:
        res = self.must("port", "ps", "--format", "json")
        text = res.stdout.strip()
        try:
            parsed = json.loads(text) if text.startswith("[") else [
                json.loads(line) for line in text.splitlines() if line.strip()
            ]
        except ValueError:
            self.fatal("port", "docker compose ps --format json printed no JSON")
        published = sorted(
            {
                (str(c.get("Service")), str(p.get("URL")), int(p.get("PublishedPort") or 0))
                for c in parsed
                for p in (c.get("Publishers") or [])
                if p.get("PublishedPort")
            }
        )
        want = [("nova", "127.0.0.1", PORT)]
        if published != want:
            shown = ", ".join(f"{s} {u}:{n}" for s, u, n in published) or "nothing"
            self.fatal("port", f"published: {shown}; expected only nova on 127.0.0.1:{PORT}")
        self.ok("port", f"only nova is published, on 127.0.0.1:{PORT}")

    def token(self) -> str:
        res = self.must("token", "exec", "-T", "nova", "cat", TOKEN_PATH)
        token = res.stdout.strip()
        if len(token) < 32:
            self.fatal("token", f"{TOKEN_PATH} holds no usable token")
        if token not in self.secrets_seen:
            self.secrets_seen.append(token)
        return token

    def health_and_auth(self, name: str, token: str) -> None:
        for path in ("/livez", "/readyz"):
            status, _ = self.http(self.url(path), None)
            if status != 200:
                self.fatal(name, f"GET {path} answered {status}")
        status, _ = self.http(self.url("/api/runs"), None)
        if status != 401:
            self.fatal(name, f"GET /api/runs without a token answered {status}, not 401")
        status, _ = self.http(self.url("/api/runs"), "x" + token)
        if status != 401:
            self.fatal(name, f"GET /api/runs with a wrong token answered {status}, not 401")
        status, _ = self.http(self.url("/api/runs"), token)
        if status != 200:
            self.fatal(name, f"GET /api/runs with the token answered {status}")
        self.ok(name, "/livez /readyz 200; /api/runs 401 with no or a wrong token, 200 with it")

    def token_logged_by_design(self) -> bool:
        return (0,) <= _version_key(self.version) <= _TOKEN_LOGGED_UNTIL

    def logs_hold_no_secret(self, name: str = "logs") -> None:
        res = self.compose("logs", "--no-color", "nova", "postgres", timeout=60)
        text = res.stdout + res.stderr
        # The dashboard prints its banner in a fixed-width panel, which can wrap a
        # long value once: one end of a 43-character token always survives.
        leaked = [
            label
            for label, value in zip(("password", "token"), self.secrets_seen[:2], strict=False)
            if value and (value[:12] in text or value[-12:] in text)
        ]
        if res.returncode != 0:
            self.fail(name, f"docker compose logs exited {res.returncode}")
        elif leaked == ["token"] and self.token_logged_by_design():
            self.warn(name, f"docker compose logs contain the token: {self.version} prints the "
                      "dashboard URL with it; releases after 0.110.0 print a fingerprint")
        elif leaked:
            self.fail(name, f"docker compose logs contain the {' and the '.join(leaked)}")
        else:
            self.ok(name, "neither the token nor the password appears in the logs")

    def logs_hold_no_startup_error(self, name: str) -> None:
        """No startup error; in the old release, only the ones it logged before the upgrade.

        The release being replaced may have defects of its own (a ``WARN``, recorded as its
        baseline on the first run). After a roll-back, a line outside that baseline means
        the old release broke on the newer schema or data, and fails.
        """
        res = self.compose("logs", "--no-color", "nova", "postgres", timeout=60)
        found = {
            line.split("|", 1)[-1].strip() for line in (res.stdout + res.stderr).splitlines()
            if any(marker in line for marker in _STARTUP_ERRORS)
        }
        new = sorted(found - self.baseline_errors)
        if res.returncode != 0:
            self.fail(name, f"docker compose logs exited {res.returncode}")
        elif self.legacy and not self.baseline_taken:  # the first look: record the baseline
            self.baseline_errors, self.baseline_taken = found, True
            if found:
                self.warn(name, f"{len(found)} startup error line(s) in {self.version}, the "
                          f"release being upgraded from; first: "
                          f"{self.redact(sorted(found)[0])[:160]}")
            else:
                self.ok(name, "no startup error in the logs")
        elif self.legacy and found and not new:
            self.warn(name, f"{len(found)} startup error line(s) in {self.version}, all logged "
                      "before the upgrade too")
        elif found:
            shown = new or sorted(found)
            self.fail(name, f"{len(shown)} startup error line(s), first: "
                      f"{self.redact(shown[0])[:160]}")
        else:
            self.ok(name, "no startup error in the logs")

    def evidence(self, name: str = "capture") -> str:
        self.must("seal-init", "exec", "-T", "nova", "nova", "seal", "init")
        res = self.must(name, "exec", "-T", "nova", "nova", "capture", "-o", CAPSULE_DIR,
                        "--", "python", "-c", "print(42)", timeout=300)
        match = _RUN_ID_RE.search(res.stdout + res.stderr)
        if match is None:
            self.fatal(name, "nova capture printed no run_id")
        run_id = match.group(1)
        self.ok(name, f"capsule {run_id} written to {CAPSULE_DIR}")
        return run_id

    def verify(self, name: str, run_id: str, token: str) -> None:
        res = self.compose("exec", "-T", "nova", "nova", "verify", f"{CAPSULE_DIR}/{run_id}",
                           timeout=120)
        if res.returncode != 0 or "signature_ok=True" not in res.stdout.replace("\n", " "):
            self.fatal(name, f"nova verify exited {res.returncode} without signature_ok=True")
        self.wait_until_listed(name, run_id, token)
        self.ok(name, f"capsule {run_id} verifies (signature_ok=True) and is listed")

    def wait_until_listed(self, name: str, run_id: str, token: str) -> None:
        """Poll GET /api/runs until it lists ``run_id``, for ``LIST_WAIT_SECONDS`` at most.

        A new capture is listed only after the server's next index pass. Any answer
        other than 200 fails at once: waiting cannot explain it.
        """
        deadline = self.monotonic() + LIST_WAIT_SECONDS
        while True:
            status, body = self.http(self.url("/api/runs"), token)
            try:
                listed = {r.get("run_id") for r in json.loads(body).get("runs", [])}
            except (ValueError, AttributeError):
                listed = set()
            if status == 200 and run_id in listed:
                return
            if status != 200 or self.monotonic() >= deadline:
                self.fatal(name, f"run {run_id} is not listed by GET /api/runs ({status})")
            self.sleep(1)

    def psql(self, name: str, sql: str) -> str:
        res = self.must(name, "exec", "-T", "postgres", "psql", "-U", "nova", "-d", "nova",
                        "-v", "ON_ERROR_STOP=1", "-tAc", sql)
        return res.stdout.strip()

    def after_restart(self, name: str, token: str, run_id: str, marker: str) -> None:
        if self.token() != token:
            self.fatal(name, f"the token in {TOKEN_PATH} changed")
        self.health_and_auth(f"{name}-auth", token)
        self.logs_hold_no_secret(f"{name}-logs")
        self.logs_hold_no_startup_error(f"{name}-startup")
        self.verify(f"{name}-capsule", run_id, token)
        got = self.psql(f"{name}-db", f"SELECT v FROM {_MARKER_TABLE}")
        if got != marker:
            self.fatal(f"{name}-db", "the row written to PostgreSQL before is gone")
        self.ok(name, "token, capsule and PostgreSQL row survived")

    def backup(self) -> None:
        """The README's pre-upgrade ``pg_dump``, into the old bundle's directory."""
        dump = self.dir / "pre-upgrade.dump"
        # The README's command as written, run in the old bundle's directory through a
        # host shell: the dump is binary and goes straight to the file.
        res = self.run(["sh", "-c", _BACKUP_COMMAND], self.dir, 300)
        if res.returncode != 0:
            self.fatal("backup", f"the README's pg_dump command exited {res.returncode}: "
                       + self.redact(res.stderr.strip())[-200:])
        head = dump.read_bytes()[:5] if dump.is_file() else b""
        if head != b"PGDMP":
            self.fatal("backup", "the README's pg_dump command wrote no custom-format dump")
        self.ok("backup", f"pg_dump custom-format backup, {dump.stat().st_size} bytes")

    def upgrade(self, old_dir: Path, token: str, run_id: str, marker: str) -> str:
        """Unpack the new bundle beside the old one and switch the stack over to it."""
        old_version = self.version
        self.unpack(self.bundle, "upgrade-unpack")
        # Copy .env first: from here on teardown runs in the new directory, and compose
        # refuses every command there (``down -v`` included) without the password.
        try:
            fd = os.open(self.dir / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write((old_dir / ".env").read_bytes())
        except OSError as exc:
            self.top = old_dir  # tear down where the stack runs
            self.fatal("upgrade-env", f"cannot copy .env: {exc}")
        self.ok("upgrade-env", f".env copied from {old_dir.name}/ (mode 0600)")
        if _version_key(self.version) <= _version_key(old_version):
            self.fatal("upgrade-unpack", f"{self.version} is not newer than {old_version}: "
                       "pass the older bundle with --upgrade-from")
        self.sums("upgrade-sums")
        self.preflight("upgrade-preflight", port_in_use=True)
        res = self.run(["docker", "compose", "down"], old_dir, 180)
        if res.returncode != 0:
            self.fatal("upgrade-down", f"docker compose down in {old_dir.name}/ exited "
                       f"{res.returncode}")
        self.ok("upgrade-down", f"{old_version} stopped, volumes kept")
        self.legacy = False
        self.must("upgrade-pull", "pull", "--quiet", timeout=900)
        self.ok("upgrade-pull", "pinned images pulled")
        self.start("upgrade-up")
        self.port()
        self.after_restart("upgrade", token, run_id, marker)
        new_run = self.evidence("upgrade-capture")
        self.verify("upgrade-verify", new_run, token)
        self.ok("upgrade-done", f"{old_version} -> {self.version}")
        return old_version

    def rollback(self, old_dir: Path, old_version: str, token: str, run_id: str,
                 marker: str) -> None:
        """The README's roll-back: ``down`` in the new directory, ``up`` in the old one.

        The restore runs in both cases. Only an old release that refuses the newer schema
        needs it, but skipping it otherwise would leave the README's commands unproven.
        """
        new_dir, new_version = self.dir, self.version
        # written after the backup, so only a real restore makes it disappear
        self.psql("db-write-later", f"CREATE TABLE {_LATER_TABLE} (v text)")
        self.must("rollback-down", "down", timeout=180)
        self.ok("rollback-down", f"{new_version} stopped, volumes kept")
        self.top, self.version, self.legacy = old_dir, old_version, True
        res = self.compose("up", "-d", "--wait", "--wait-timeout", str(self.wait_timeout),
                           timeout=self.wait_timeout + 60)
        if res.returncode == 0:
            self.ok("rollback-up", "services healthy on the schema the newer release left")
            self.after_restart("rollback", token, run_id, marker)
        else:
            self.warn("rollback-up", f"{old_version} did not start on the schema "
                      f"{new_version} left ({self.last_log_line('nova')}); restoring the "
                      "pre-upgrade backup, as the README says")
        self.restore()
        self.after_restart("restored", token, run_id, marker)
        old_run = self.evidence("rollback-capture")
        self.verify("rollback-verify", old_run, token)
        self.ok("rollback-done", f"{new_version} -> {old_version} (from {new_dir.name}/ back "
                f"to {old_dir.name}/)")

    def last_log_line(self, service: str) -> str:
        """The last error line of ``service``'s recent log, else its last line."""
        res = self.compose("logs", "--no-color", "--tail", "60", service, timeout=60)
        lines = [ln.split("|", 1)[-1].strip() for ln in res.stdout.splitlines() if ln.strip()]
        errors = [ln for ln in lines if re.search(r"Error|FATAL|ERROR|already exists", ln)]
        pick = errors[-1] if errors else (lines[-1] if lines else "no log output")
        return self.redact(pick)[:160]

    def shell(self, name: str, command: str, timeout: int = 300) -> None:
        """Run one of the README's command lines verbatim, in the current bundle directory."""
        res = self.run(["sh", "-c", command], self.dir, timeout)
        if res.returncode != 0:
            self.fatal(name, f"the README's command exited {res.returncode}: "
                       + self.redact(res.stderr.strip())[-200:])

    def restore(self) -> None:
        """The README's restore: keep the current database, then a fresh volume and the backup."""
        self.shell("restore-save", _SAVE_COMMAND)
        head = (self.dir / "post-upgrade.dump").read_bytes()[:5]
        if head != b"PGDMP":
            self.fatal("restore-save", "the README's pg_dump command wrote no dump")
        self.ok("restore-save", "post-upgrade database kept in post-upgrade.dump")
        self.must("restore-down", "down", timeout=180)
        res = self.run(["docker", "volume", "rm", f"{PROJECT}_pg-data"], self.dir, 60)
        if res.returncode != 0:
            self.fatal("restore-volume", f"docker volume rm exited {res.returncode}: "
                       + self.redact(res.stderr.strip())[-200:])
        self.ok("restore-volume", f"{PROJECT}_pg-data removed")
        self.must("restore-db", "up", "-d", "--wait", "--wait-timeout", str(self.wait_timeout),
                  "postgres", timeout=self.wait_timeout + 60)
        self.shell("restore-wait", _WAIT_COMMAND, timeout=180)
        self.shell("restore-roles", _ROLES_COMMAND)
        self.shell("restore-db", _RESTORE_COMMAND, timeout=600)
        self.ok("restore-db", "pre-upgrade backup restored into a fresh PostgreSQL volume, "
                "with its roles and grants")
        self.start("restore-up")
        # The old release's own start cannot make this table, so its absence means the
        # database is the backup's, not the one the newer release left.
        if self.psql("restore-state", f"SELECT to_regclass('{_LATER_TABLE}') IS NULL") != "t":
            self.fatal("restore-state", "a table written after the backup is still there: the "
                       "database was not replaced by the backup")
        self.ok("restore-state", "what was written after the backup is gone")

    def teardown(self) -> None:
        if self.top is None or self.keep:
            return
        if not (self.dir / ".env").is_file():
            # compose refuses every command here without the password, and nothing was
            # started from this directory
            self.ok("teardown", "nothing was started")
            return
        res = self.compose("down", "-v", "--remove-orphans", timeout=180)
        if res.returncode != 0:
            self.fail("teardown", f"docker compose down -v exited {res.returncode}")
        else:
            self.ok("teardown", "stack and volumes removed")

    def diagnostics(self) -> None:
        if self.top is None:
            return
        for args in (("ps", "-a"), ("logs", "--no-color", "--tail", "60")):
            res = self.compose(*args, timeout=60)
            self.out(f"--- docker compose {' '.join(args)} ---")
            self.out(self.redact(res.stdout + res.stderr).rstrip())

    def main(self) -> int:
        what = ""
        try:
            self.workdir.mkdir(parents=True, exist_ok=True)
            self.refuse_existing_project()
            self.legacy = self.upgrade_from is not None
            self.unpack(self.upgrade_from)
            self.sums()
            self.env()
            self.preflight()
            self.must("pull", "pull", "--quiet", timeout=900)
            self.ok("pull", "pinned images pulled")
            self.start("up")
            self.port()
            token = self.token()
            self.health_and_auth("auth", token)
            self.logs_hold_no_secret()
            self.logs_hold_no_startup_error("startup")
            run_id = self.evidence()
            self.verify("verify", run_id, token)
            marker = secrets.token_hex(8)
            self.psql("db-write", f"CREATE TABLE {_MARKER_TABLE} (v text); "
                      f"INSERT INTO {_MARKER_TABLE} VALUES ('{marker}')")
            if self.upgrade_from is not None:
                old_dir = self.dir
                self.backup()
                old_version = self.upgrade(old_dir, token, run_id, marker)
                new_version = self.version
                self.rollback(old_dir, old_version, token, run_id, marker)
                what = f"upgrade {old_version} -> {new_version} and roll-back"
            else:
                self.must("restart", "restart", timeout=300)
                self.start("restart-up")
                self.after_restart("restart", token, run_id, marker)
                self.must("down", "down", timeout=180)
                self.ok("down", "stack stopped, volumes kept")
                self.start("up-again")
                self.after_restart("up-again", token, run_id, marker)
                what = self.version
        except SmokeError:
            self.diagnostics()
        finally:
            self.teardown()
        if self.failures:
            self.out(f"\n{len(self.failures)} check(s) failed: {', '.join(self.failures)}")
            return 1
        self.out(f"\nCompose bundle {what}: every check passed")
        return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deploy a Compose release bundle on this host and check it end to end."
    )
    parser.add_argument("bundle", type=Path, help="novafabric-compose-<version>.tar.gz")
    parser.add_argument("--workdir", type=Path, required=True,
                        help="empty directory to unpack into; the data directory goes here too")
    parser.add_argument("--sudo-chown", action="store_true",
                        help=f"chown the data directory to uid {CONTAINER_UID} with sudo, "
                        "as the bundle README tells an operator who is not that uid")
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    parser.add_argument("--wait-timeout", type=int, default=300, metavar="SECONDS")
    parser.add_argument("--upgrade-from", type=Path, metavar="OLD_BUNDLE",
                        help="deploy this older bundle first, then upgrade to BUNDLE and roll "
                        "back, as the bundle README describes")
    args = parser.parse_args(argv)
    smoke = Smoke(bundle=args.bundle, workdir=args.workdir, sudo_chown=args.sudo_chown,
                  keep=args.keep, wait_timeout=args.wait_timeout,
                  upgrade_from=args.upgrade_from)
    return smoke.main()


if __name__ == "__main__":
    sys.exit(main())
