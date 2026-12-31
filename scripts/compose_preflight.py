#!/usr/bin/env python3
"""Read-only preflight for the single-host Docker Compose deployment (#232).

Run it before ``docker compose up``. It reports one line per check, ``PASS``,
``WARN``, ``FAIL`` or ``SKIP``, with a one-line ``fix:`` under anything that
needs one, and exits 1 only when a check FAILs:

* ``docker`` / ``docker-daemon`` / ``compose`` — the Docker CLI is on
  ``PATH``, the daemon answers ``docker info`` with Linux containers, and the
  Compose v2 plugin (``docker compose``) is installed;
* ``host-arch`` — the host architecture is one the published image is built
  for (``linux/amd64``, ``linux/arm64``);
* ``compose-file`` — the compose file exists and is not an unrendered bundle
  template;
* ``env-file`` — the ``.env`` Compose reads is a regular file that neither
  group nor others can read;
* ``secret:<NAME>`` — every required ``${NAME:?...}`` variable is set (in the
  ``.env`` file or the shell environment, which overrides it), is not empty,
  not a placeholder or a known demonstration value; short values and values
  that would break the DSN the compose file builds from them are WARN;
* ``port:<ip>:<port>`` — each host port the active services publish is free,
  and is bound to loopback (all interfaces is WARN);
* ``data-dir`` / ``disk:<path>`` — the bind-mounted data directories exist and
  the container user (uid 1000) can write them; free space under the data
  directory and Docker's root directory;
* ``image:<service>`` — each image is pinned by digest (tag-only is WARN);
* ``auth-tls:<service>`` — for each NovaFabric service, the authentication and
  TLS posture its ``environment:`` sets up (``NOVA_MODE``, ``NOVA_TLS_*``,
  ``NOVAFABRIC_SERVER_INSECURE_NO_AUTH`` and its public acknowledgement), read
  against where its ports are published. Disabled authentication published
  beyond loopback, or a setting the server refuses to start with, is FAIL;
  plain HTTP beyond loopback, disabled authentication on loopback, a setting
  that has no effect in its mode, or one this check cannot read is WARN.
  ``network_mode: host`` counts as published beyond loopback.
  Setting values are never printed, and certificate paths (inside the
  container) are not checked;
* ``backup`` / ``disk:backup`` — with ``--backup-dir``, the directory backups are
  written to exists and this user can write it, and its newest backup file
  (``*.tar.gz``, ``*.tgz``, ``*.dump``, ``*.sql``, ``*.sql.gz``) is at most
  ``--max-backup-age-days`` old; no backup yet, an older one or one dated in the
  future is WARN, and empty files are not backups. Without
  ``--backup-dir`` it is SKIP: backups go wherever ``nova backup create -o`` or
  ``pg_dump --file`` put them, so there is nothing to look at by default.

It is strictly read-only and offline. It never writes, creates, ``chmod``\\ s
or deletes a file; never starts, stops or pulls a container or image; never
binds a socket (a port check is one TCP ``connect`` to a literal IP address,
closed at once); never resolves a host name and never contacts a registry or
any other service beyond the local Docker daemon (``docker info``,
``docker compose version``). It never runs ``docker compose config``, which
prints resolved secrets. A secret value is never printed: checks report
variable names, sources and lengths only.

The compose file is read as text, not with a YAML library (standard library
only, so it runs on a host with nothing but Python 3). It understands the
block style ``deploy/docker/docker-compose.yml`` and the release bundle's
``compose.yaml`` use: ``services:`` at the top level, per service ``image:``,
``build:``, ``profiles:``, a ``ports:`` list of short-form mappings and an
``environment:`` block (``KEY: value`` or ``- KEY=value`` items). Other forms
(long-form ports, anchors, ``env_file:``) are reported as WARN, never guessed.

Usage::

    python3 scripts/compose_preflight.py                     # source-tree stack
    python3 scripts/compose_preflight.py --profile prod
    python3 scripts/compose_preflight.py --compose-file /srv/novafabric-compose-X.Y.Z/compose.yaml
    python3 scripts/compose_preflight.py --backup-dir /srv/novafabric-backups
    python3 scripts/compose_preflight.py --json
"""

from __future__ import annotations

import argparse
import errno
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COMPOSE_FILE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"

Status = Literal["PASS", "WARN", "FAIL", "SKIP"]

#: uid the NovaFabric image runs as (``deploy/docker/Dockerfile``: ``USER nova``,
#: uid/gid 1000). Bind-mounted data directories must be writable by it.
CONTAINER_UID = 1000
CONTAINER_GID = 1000

#: Host architectures the published image is built for
#: (``.github/workflows/release-image.yml``: linux/amd64, linux/arm64).
SUPPORTED_ARCHES = frozenset({"x86_64", "amd64", "aarch64", "arm64"})

#: Both compose files mount ``${NOVA_DATA_DIR:-${HOME}/novafabric-data}``.
DATA_DIR_VAR = "NOVA_DATA_DIR"
DATA_DIR_DEFAULT_NAME = "novafabric-data"
DATA_SUBDIRS = ("capsules", "nova")

#: Free space below this is a FAIL; below ``--min-free-gib`` a WARN.
HARD_MIN_FREE_BYTES = 1 << 30
DEFAULT_MIN_FREE_GIB = 5.0

#: A secret shorter than this is a WARN. compose_bootstrap.py writes 64 hex chars
#: (65 for the NATS password, which starts with a letter).
MIN_SECRET_CHARS = 16

#: Values that are never a real secret: the demonstration passwords earlier
#: compose files hardcoded (see compose_bootstrap.KNOWN_DEMO_VALUES) and common
#: placeholders.
PLACEHOLDER_VALUES = frozenset(
    {
        "nova",
        "novapass",
        "password",
        "passwd",
        "secret",
        "changeme",
        "change-me",
        "change_me",
        "example",
        "placeholder",
        "todo",
        "xxx",
        "none",
        "null",
    }
)

#: Files a backup directory holds (docs/ops/backup-restore.md: ``nova backup create
#: -o *.tar.gz``, ``pg_dump --format=custom --file=*.dump``, plain SQL dumps).
BACKUP_SUFFIXES = (".tar.gz", ".tgz", ".dump", ".sql", ".sql.gz")
DEFAULT_MAX_BACKUP_AGE_DAYS = 7.0
#: A backup dated further ahead than this is clock skew, not a fresh backup.
BACKUP_FUTURE_SLACK_S = 300.0
PORT_PROBE_TIMEOUT_S = 0.5
DOCKER_TIMEOUT_S = 15.0

#: Characters that must be percent-encoded inside a URL's userinfo.
_DSN_UNSAFE = frozenset("@:/?#%[] \t")

_REQUIRED_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*):?\?")
# ``$$`` (a literal ``$``), ``${NAME}``, ``${NAME<op>arg}`` with op in :- - :? ? :+ +,
# and unbraced ``$NAME``. A nested default (``${A:-${B}}``) is left unmatched.
_VAR_REF_RE = re.compile(
    r"\$(?:\$|\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])([^${}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))"
)
# Compose's .env parser (compose-go dotenv): whitespace that is not a line break,
# the ``export`` prefix, and the escapes a double-quoted value expands.
_ENV_SPACE = frozenset("\t\v\f\r \x85\xa0")
_ENV_EXPORT_RE = re.compile(r"export\s+")
_ENV_ESCAPE_RE = re.compile(r"\\(?:[abcfnrtv$\"\\]|0[0-7]{0,3})")
_ENV_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "c": "\\c",  # listed by compose-go's regex but not a Go escape: kept as is
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "$": "$",
    '"': '"',
    "\\": "\\",
}
_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*):(?:\s+(.*))?$")
_PORT_RE = re.compile(
    r"^(?:(?P<ip>\[[0-9A-Fa-f:.]+\]|[0-9.]+):)?(?P<host>\d{1,5}):(?P<ctr>\d{1,5})"
    r"(?:/(?P<proto>tcp|udp|sctp))?$"
)
_PLACEHOLDER_MARK_RE = re.compile(r"^<.*>$|^\$\{|change.?me|your[_-]?password", re.IGNORECASE)
_TEMPLATE_MARK_RE = re.compile(r"@[A-Z][A-Z0-9_]*@")


@dataclass(frozen=True)
class Check:
    """One check's outcome. ``fix`` is a single line; empty for PASS/SKIP."""

    name: str
    status: Status
    detail: str
    fix: str = ""


@dataclass
class Service:
    name: str
    image: str | None = None
    build: bool = False
    profiles: list[str] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)
    #: ``environment:`` entries in order; a value of None is a pass-through
    #: (``- KEY``), which Compose fills from the shell or ``.env``.
    environment: list[tuple[str, str | None]] = field(default_factory=list)
    #: The block was in a form this parser does not read (a flow mapping).
    environment_unread: bool = False
    env_file: bool = False
    #: ``network_mode:`` as written (``host`` publishes every listener).
    network_mode: str | None = None


@dataclass(frozen=True)
class ComposeModel:
    services: list[Service]
    required_vars: list[str]
    dsn_vars: frozenset[str]
    template: bool


Runner = Callable[[list[str]], "tuple[int, str] | None"]


# ── Parsing ──────────────────────────────────────────────────────────────────


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _flow_list(value: str) -> list[str]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        return [_unquote(item) for item in value[1:-1].split(",") if item.strip()]
    return [_unquote(value)] if value else []


def _content_lines(text: str) -> list[str]:
    """Lines that are not blank, full-line comments or ``#@`` template notes."""
    return [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
    ]


def parse_compose(text: str) -> ComposeModel:
    """Read services, required variables and DSN-embedded variables from *text*."""
    services: list[Service] = []
    in_services = False
    svc_indent: int | None = None
    key_indent: int | None = None
    current: Service | None = None
    list_key: str | None = None
    env_indent: int | None = None

    lines = _content_lines(text)
    for line in lines:
        indent = len(line) - len(line.lstrip())
        content = line.strip()
        if indent == 0:
            in_services = content == "services:"
            current, list_key = None, None
            continue
        if not in_services:
            continue
        if svc_indent is None:
            svc_indent = indent
        if indent == svc_indent:
            current, key_indent, list_key = None, None, None
            match = _KEY_RE.match(content)
            if match and not match.group(2):
                current = Service(name=match.group(1))
                services.append(current)
            continue
        if current is None or indent < svc_indent:
            continue
        if key_indent is None:
            key_indent = indent
        if indent == key_indent and list_key and content.startswith("-"):
            # A block sequence may sit at its key's own indent (valid YAML).
            if list_key == "environment":
                if not _read_env_line(current, content):
                    current.environment_unread = True
            else:
                getattr(current, list_key).append(_unquote(content[1:]))
            continue
        if indent == key_indent:
            list_key = None
            match = _KEY_RE.match(content)
            if not match:
                continue
            key, value = match.group(1), (match.group(2) or "").strip()
            if key == "image":
                current.image = _unquote(value)
            elif key == "build":
                current.build = True
            elif key == "env_file":
                current.env_file = True
            elif key == "network_mode":
                current.network_mode = _unquote(value)
            elif key == "environment":
                if value:
                    current.environment_unread = not _read_env_items(
                        current, _flow_list(value) if value.startswith("[") else None
                    )
                else:
                    list_key, env_indent = key, None
            elif key in ("profiles", "ports"):
                if value:
                    getattr(current, key).extend(_flow_list(value))
                else:
                    list_key = key
            continue
        if list_key == "environment" and indent > key_indent:
            if env_indent is None:
                env_indent = indent
            if indent != env_indent or not _read_env_line(current, content):
                current.environment_unread = True  # never guessed: the check says so
            continue
        if list_key and indent > key_indent and content.startswith("-"):
            getattr(current, list_key).append(_unquote(content[1:]))

    body = "\n".join(lines)
    required = sorted(set(_REQUIRED_VAR_RE.findall(body)))
    dsn_vars = frozenset(
        name
        for name in required
        if re.search(r"://[^\s]*\$\{" + re.escape(name) + r"[:?}]", body) is not None
    )
    return ComposeModel(
        services=services,
        required_vars=required,
        dsn_vars=dsn_vars,
        template=_TEMPLATE_MARK_RE.search(body) is not None,
    )


def _env_value(raw: str) -> str:
    """A Compose ``environment:`` value: unquoted, without a trailing comment."""
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        return raw[1:end] if end > 0 else raw[1:]
    return re.sub(r"\s+#.*$", "", raw)


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_ENV_MAP_RE = re.compile(
    r"""^(?P<q>["']?)(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)(?P=q):(?:\s+(?P<val>.*))?$"""
)


def _read_env_line(service: Service, content: str) -> bool:
    """One line of a block ``environment:``; False when its form is not understood.

    ``- KEY=value``, ``KEY: value`` and a quoted key are read. ``- KEY`` and a
    ``KEY:`` with no value are pass-throughs (None): Compose resolves them from
    the shell or ``.env`` and leaves them unset otherwise (Compose specification,
    ``environment``). Merge keys, anchors, aliases and block scalars are not read.
    """
    if content.startswith("-"):
        item = _env_value(content[1:])
        key, sep, value = item.partition("=")
        key = key.strip()
        if not _ENV_NAME_RE.match(key):
            return False
        service.environment.append((key, value if sep else None))
        return True
    match = _ENV_MAP_RE.match(content)
    if not match:
        return False
    raw = (match.group("val") or "").strip()
    if raw[:1] in ("|", ">", "&", "*", "{", "["):
        return False
    service.environment.append((match.group("key"), _env_value(raw) if raw else None))
    return True


def _read_env_items(service: Service, items: list[str] | None) -> bool:
    """A flow-list ``environment: [K=v, ...]``; False for any other inline form."""
    if items is None:
        return False
    return all(_read_env_line(service, "- " + item) for item in items)


class EnvSyntaxError(ValueError):
    """Compose would refuse this .env file. Carries a line number, never a value."""

    def __init__(self, line: int, problem: str) -> None:
        super().__init__(f"line {line}: {problem}")
        self.line = line
        self.problem = problem


def _expand_env_escape(match: re.Match[str]) -> str:
    seq = match.group(0)[1:]
    if seq.startswith("0"):
        # compose-go rewrites \0ddd to Go's \ddd, which takes exactly three
        # octal digits; anything shorter is not an escape and stays as written.
        return chr(int(seq[1:], 8)) if len(seq) == 4 else match.group(0)
    return _ENV_ESCAPES[seq]


def parse_env(
    text: str, lookup: Callable[[str], str | None] | None = None
) -> dict[str, str | None]:
    """Parse a Compose ``.env`` file the way ``docker compose`` does.

    A port of compose-go's ``dotenv`` parser (compose-spec/compose-go,
    ``dotenv/parser.go``), following the rules in the Docker docs, "Syntax for
    environment files"
    (https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/#env-file-syntax):

    * a line whose first non-blank character is ``#`` is a comment;
    * an optional ``export`` prefix; ``=`` or ``:`` separates key and value;
      spaces around the value are ignored;
    * unquoted: the value runs to the end of the line, and an inline comment
      starts at `` #`` (a space before the ``#``): ``VAR=VAL # c`` is ``VAL``,
      ``VAR=VAL# c`` is ``VAL# c``;
    * quoted (``'`` or ``"``): the value runs to the matching unescaped quote
      (it may span lines) and keeps any ``#``; whatever follows the closing
      quote on that line is a comment; ``\\`` escapes the quote character;
      a double-quoted value also expands ``\\n``, ``\\t``, ``\\\\`` and the
      other escapes compose-go supports; a single-quoted value is literal;
    * a bare ``KEY`` line (no separator) takes the value from the shell, so it
      adds nothing here.

    Unquoted and double-quoted values are interpolated (``${VAR}``, ``$VAR``,
    defaults) from *lookup* (the shell environment) and then from keys earlier
    in the file. A value this cannot resolve is stored as ``None``: the key is
    set, but its value is unknown to the preflight.

    Raises :class:`EnvSyntaxError` where Compose reports a parse error.
    """
    values: dict[str, str | None] = {}

    def resolve(name: str) -> str | None:
        found = lookup(name) if lookup is not None else None
        return found if found is not None else values.get(name)

    pos, end = 0, len(text)
    while True:
        while pos < end and text[pos].isspace():
            pos += 1
        if pos >= end:
            break
        if text[pos] == "#":
            newline = text.find("\n", pos)
            if newline == -1:
                break
            pos = newline
            continue
        line = text.count("\n", 0, pos) + 1
        export = _ENV_EXPORT_RE.match(text, pos)
        if export:
            pos += len("export")
            while pos < end and text[pos] in _ENV_SPACE:
                pos += 1

        start, delim = pos, ""
        while pos < end:
            char = text[pos]
            if char in "=:\n":
                delim = char
                break
            if char in _ENV_SPACE or char in "_.-[]" or char.isalnum():
                pos += 1
                continue
            raise EnvSyntaxError(line, "unexpected character in a variable name")
        key = text[start:pos].rstrip()
        if not key:
            raise EnvSyntaxError(line, "key cannot be empty")
        if " " in key:
            raise EnvSyntaxError(line, "key cannot contain a space")
        if delim in ("", "\n"):  # bare KEY: inherited from the shell
            continue
        pos += 1
        while pos < end and text[pos] in _ENV_SPACE:
            pos += 1

        value: str | None
        if pos < end and text[pos] in "\"'":
            quote, chars, escaped, i = text[pos], [], False, pos + 1
            while i < end:
                char = text[i]
                if char != quote:
                    if not escaped and char == "\\":
                        escaped = True
                    else:
                        if escaped:
                            escaped = False
                            chars.append("\\")
                        chars.append(char)
                    i += 1
                    continue
                if escaped:  # an escaped quote character
                    escaped = False
                    chars.append(char)
                    i += 1
                    continue
                break
            else:
                raise EnvSyntaxError(line, "unterminated quoted value")
            value = "".join(chars)
            if quote == '"':
                value = interpolate(_ENV_ESCAPE_RE.sub(_expand_env_escape, value), resolve)
            pos = i + 1
        else:
            newline = text.find("\n", pos)
            stop = end if newline == -1 else newline
            raw = text[pos:stop].split(" #", 1)[0].rstrip()
            value = interpolate(raw, resolve)
            pos = stop
        values[key] = value
    return values


def active_services(model: ComposeModel, profiles: Iterable[str]) -> list[Service]:
    """Services Compose starts: those without ``profiles:`` plus the named ones."""
    wanted = set(profiles)
    return [s for s in model.services if not s.profiles or wanted & set(s.profiles)]


def interpolate(value: str, lookup: Callable[[str], str | None]) -> str | None:
    """Resolve Compose interpolation in *value*; None if any of it cannot be resolved.

    Handles ``$$``, ``$VAR``, ``${VAR}`` and the ``:-`` ``-`` ``:+`` ``+`` ``:?``
    ``?`` forms (an unset plain variable becomes empty, as in Compose). A
    required variable that is unset, or a form this does not parse (a nested
    default), makes the whole value unresolved.
    """
    unresolved = False

    def repl(match: re.Match[str]) -> str:
        nonlocal unresolved
        if match.group(0) == "$$":
            return "$"
        name = match.group(1) or match.group(4)
        op, arg = match.group(2), match.group(3) or ""
        found = lookup(name)
        if op == ":-":
            return found if found else arg
        if op == "-":
            return arg if found is None else found
        if op == ":+":
            return arg if found else ""
        if op == "+":
            return "" if found is None else arg
        if op in (":?", "?") and (found is None or (op == ":?" and not found)):
            unresolved = True
            return ""
        return found or ""

    out = _VAR_REF_RE.sub(repl, value)
    if unresolved or "$" in _VAR_REF_RE.sub("", value):
        return None
    return out


# ── Process / host probes (mocked in tests) ──────────────────────────────────


def _run(argv: list[str]) -> tuple[int, str] | None:
    """Run a read-only local command; None if it is missing or times out."""
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            argv,
            capture_output=True,
            text=True,
            timeout=DOCKER_TIMEOUT_S,
            check=False,
            env={**os.environ, "DOCKER_CLI_HINTS": "false"},
        )
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired):
        return None
    return proc.returncode, (proc.stdout or "").strip()


def _connect_probe(address: str, port: int) -> int:
    """errno of one TCP connect to a literal IP (0 = something is listening)."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(PORT_PROBE_TIMEOUT_S)
        try:
            return sock.connect_ex((address, port))
        except TimeoutError:
            return errno.ETIMEDOUT
        except OSError as exc:
            return exc.errno or errno.EIO


def _disk_free(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


# ── Checks ───────────────────────────────────────────────────────────────────


def check_docker(which: Callable[[str], str | None] = shutil.which) -> Check:
    path = which("docker")
    if path is None:
        return Check(
            "docker",
            "FAIL",
            "the docker CLI is not on PATH",
            "install Docker Engine (https://docs.docker.com/engine/install/)",
        )
    return Check("docker", "PASS", f"docker CLI at {path}")


@dataclass(frozen=True)
class DaemonInfo:
    version: str
    root_dir: str
    os_type: str
    arch: str


def check_daemon(run: Runner) -> tuple[Check, DaemonInfo | None]:
    out = run(
        [
            "docker",
            "info",
            "--format",
            "{{.ServerVersion}}|{{.DockerRootDir}}|{{.OSType}}|{{.Architecture}}",
        ]
    )
    if out is None or out[0] != 0:
        return (
            Check(
                "docker-daemon",
                "FAIL",
                "`docker info` failed: the daemon is not running or this user may not use it",
                "start Docker, and run as a user allowed to use it "
                "(docker group, or rootless Docker)",
            ),
            None,
        )
    parts = out[1].splitlines()[-1].split("|") if out[1] else []
    if len(parts) != 4 or not parts[0]:
        return (
            Check("docker-daemon", "WARN", "`docker info` answered in an unexpected format"),
            None,
        )
    info = DaemonInfo(*parts)
    if info.os_type != "linux":
        return (
            Check(
                "docker-daemon",
                "FAIL",
                f"Docker {info.version} runs {info.os_type} containers; "
                "the stack needs Linux containers",
                "switch Docker to Linux containers",
            ),
            info,
        )
    return Check("docker-daemon", "PASS", f"Docker Engine {info.version} (linux)"), info


def check_compose_plugin(run: Runner) -> Check:
    out = run(["docker", "compose", "version", "--short"])
    if out is None or out[0] != 0 or not out[1]:
        return Check(
            "compose",
            "FAIL",
            "`docker compose` (the Compose v2 plugin) is not available",
            "install the Docker Compose v2 plugin (docker-compose v1 is not supported)",
        )
    version = out[1].splitlines()[-1].strip().lstrip("v")
    major = version.split(".", 1)[0]
    if not major.isdigit() or int(major) < 2:
        return Check(
            "compose",
            "FAIL",
            f"Docker Compose {version} is older than v2",
            "install the Docker Compose v2 plugin",
        )
    return Check("compose", "PASS", f"Docker Compose {version}")


def check_arch(daemon: DaemonInfo | None) -> Check:
    arch = (daemon.arch if daemon else "") or platform.machine()
    if arch.lower() in SUPPORTED_ARCHES:
        return Check("host-arch", "PASS", f"{arch} (the image is published for amd64 and arm64)")
    return Check(
        "host-arch",
        "FAIL",
        f"{arch or 'unknown'}: the NovaFabric image is published for "
        "linux/amd64 and linux/arm64 only",
        "use an amd64 or arm64 host",
    )


def check_compose_file(path: Path) -> tuple[Check, ComposeModel | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Check("compose-file", "FAIL", f"{path} does not exist", "pass --compose-file"), None
    except (OSError, UnicodeDecodeError) as exc:
        return (
            Check("compose-file", "FAIL", f"{path} cannot be read ({type(exc).__name__})"),
            None,
        )
    model = parse_compose(text)
    if model.template:
        return (
            Check(
                "compose-file",
                "FAIL",
                f"{path} is an unrendered template (it still holds @PLACEHOLDER@ markers)",
                "use the compose.yaml of a built bundle (scripts/build_compose_bundle.py build)",
            ),
            model,
        )
    if not model.services:
        return (
            Check("compose-file", "FAIL", f"{path} declares no services this check can read"),
            None,
        )
    names = ", ".join(s.name for s in model.services)
    return Check("compose-file", "PASS", f"{path}: services {names}"), model


def read_env_file(
    path: Path, environ: Mapping[str, str] | None = None
) -> tuple[Check, dict[str, str | None]]:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return (
            Check(
                "env-file",
                "WARN",
                f"{path} does not exist; Compose reads required variables from the shell only",
                "create it: python3 scripts/compose_bootstrap.py (source tree) "
                "or step 2 of the bundle README",
            ),
            {},
        )
    if stat.S_ISLNK(info.st_mode):
        return (
            Check(
                "env-file",
                "FAIL",
                f"{path} is a symlink (compose_bootstrap.py refuses to write through it)",
                f"replace it with a regular file: mode 0600, owned by you ({path})",
            ),
            {},
        )
    if not stat.S_ISREG(info.st_mode):
        return Check("env-file", "FAIL", f"{path} is not a regular file"), {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return (
            Check(
                "env-file",
                "FAIL",
                f"{path} cannot be read ({type(exc).__name__})",
                "run the preflight as the user who runs docker compose",
            ),
            {},
        )
    shell = environ if environ is not None else {}
    try:
        values = parse_env(text, shell.get)
    except EnvSyntaxError as exc:
        return (
            Check(
                "env-file",
                "FAIL",
                f"{path}: docker compose cannot parse {exc.args[0]}",
                "fix that line (env-file syntax: docs.docker.com, 'Syntax for environment files')",
            ),
            {},
        )
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        return (
            Check(
                "env-file",
                "FAIL",
                f"{path} has mode {mode:04o}; group or others can access the secrets in it",
                f"chmod 600 {path}",
            ),
            values,
        )
    return Check("env-file", "PASS", f"{path} is a regular file, mode {mode:04o}"), values


def check_secrets(
    model: ComposeModel,
    env_values: Mapping[str, str | None],
    environ: Mapping[str, str],
    fix_hint: str,
) -> list[Check]:
    checks: list[Check] = []
    for name in model.required_vars:
        if name in environ:
            value, source = environ[name], "the shell environment (overrides .env)"
        else:
            value, source = env_values.get(name), ".env"
        label = f"secret:{name}"
        if value is None and name in env_values and name not in environ:
            checks.append(
                Check(
                    label,
                    "WARN",
                    f"{name} is set in .env from another variable this check cannot resolve; "
                    "not checked",
                )
            )
            continue
        if value is None or not value.strip():
            state = "is not set" if value is None else "is empty"
            checks.append(
                Check(
                    label, "FAIL", f"{name} {state}; docker compose will refuse to start", fix_hint
                )
            )
            continue
        if value.strip().lower() in PLACEHOLDER_VALUES or _PLACEHOLDER_MARK_RE.search(value):
            checks.append(
                Check(
                    label,
                    "FAIL",
                    f"{name} (from {source}) holds a placeholder or demonstration value",
                    "replace it with a random value (a volume that already uses it needs an "
                    "ALTER ROLE too, see docs/installation.md)",
                )
            )
            continue
        if name in model.dsn_vars and _DSN_UNSAFE & set(value):
            checks.append(
                Check(
                    label,
                    "WARN",
                    f"{name} (from {source}) contains characters that break the DSN the compose "
                    "file builds from it (@ : / ? # % [ ] or whitespace)",
                    "use a hex value: python3 -c 'import secrets; print(secrets.token_hex(32))'",
                )
            )
            continue
        if len(value) < MIN_SECRET_CHARS:
            checks.append(
                Check(
                    label,
                    "WARN",
                    f"{name} (from {source}) is {len(value)} characters, "
                    f"shorter than {MIN_SECRET_CHARS}",
                    "use a random 64-character hex value (compose_bootstrap.py writes one)",
                )
            )
            continue
        checks.append(Check(label, "PASS", f"{name} is set in {source} ({len(value)} characters)"))
    return checks


def _probe_target(ip: str) -> str:
    if ip in ("", "0.0.0.0"):  # noqa: S104 — a value we read, not a bind
        return "127.0.0.1"
    if ip == "::":
        return "::1"
    return ip


def check_ports(
    services: list[Service],
    lookup: Callable[[str], str | None],
    probe: Callable[[str, int], int] = _connect_probe,
) -> list[Check]:
    checks: list[Check] = []
    for service in services:
        for raw in service.ports:
            resolved = interpolate(raw, lookup)
            if resolved is None:
                checks.append(
                    Check(
                        f"port:{service.name}",
                        "WARN",
                        f"{raw!r} uses a variable this check cannot resolve; not checked",
                    )
                )
                continue
            if ":" not in resolved.split("/")[0] and resolved.split("/")[0].isdigit():
                continue  # container port only: Docker picks a free host port
            match = _PORT_RE.match(resolved)
            if not match:
                checks.append(
                    Check(
                        f"port:{service.name}",
                        "WARN",
                        f"{resolved!r} is not a short-form HOST:CONTAINER mapping; not checked",
                    )
                )
                continue
            ip = match.group("ip") or ""
            ip = ip.strip("[]")
            port = int(match.group("host"))
            shown = f"[{ip}]" if ":" in ip else (ip or "0.0.0.0")  # noqa: S104
            label = f"port:{shown}:{port}"
            if match.group("proto") in ("udp", "sctp"):
                checks.append(
                    Check(label, "SKIP", f"{service.name}: {match.group('proto')} is not probed")
                )
                continue
            try:
                loopback = bool(ip) and ipaddress.ip_address(ip).is_loopback
            except ValueError:
                checks.append(Check(label, "WARN", f"{service.name}: {ip!r} is not an IP address"))
                continue
            code = probe(_probe_target(ip), port)
            if code == 0:
                checks.append(
                    Check(
                        label,
                        "FAIL",
                        f"{service.name}: something already accepts connections on port {port}",
                        "stop what listens there (expected if this stack is already running), "
                        "or change the published port",
                    )
                )
            elif code not in (errno.ECONNREFUSED,):
                checks.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: could not probe port {port} "
                        f"({errno.errorcode.get(code, code)})",
                    )
                )
            elif not loopback:
                where = "every interface" if ip in ("", "0.0.0.0", "::") else ip  # noqa: S104
                checks.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: port {port} is free but published on {where}, "
                        "reachable from other hosts",
                        f"bind it to 127.0.0.1:{port} and use an SSH tunnel or an "
                        "authenticating TLS proxy",
                    )
                )
            else:
                checks.append(Check(label, "PASS", f"{service.name}: port {port} is free"))
    return checks


def resolve_data_dir(lookup: Callable[[str], str | None], override: Path | None) -> Path | None:
    if override is not None:
        return override
    value = lookup(DATA_DIR_VAR)
    if value:
        return Path(value)
    home = lookup("HOME")
    return Path(home) / DATA_DIR_DEFAULT_NAME if home else None


def _writable_by_container(info: os.stat_result) -> bool:
    """Can uid/gid 1000 create files in this directory (needs write + search)?

    The kernel applies exactly one permission class: the owner bits when the
    uid matches, else the group bits when the gid matches, else the other bits
    (a matching class is never widened by a later one: an owner with ``r-x`` is
    refused even when others have ``rwx``). The image's ``nova`` user has gid
    1000 and no supplementary group. ACLs are not read.
    """
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid == CONTAINER_UID:
        bits = (mode >> 6) & 0o7
    elif info.st_gid == CONTAINER_GID:
        bits = (mode >> 3) & 0o7
    else:
        bits = mode & 0o7
    return bits & 0o3 == 0o3


def check_data_dir(data_dir: Path | None) -> Check:
    if data_dir is None:
        return Check("data-dir", "SKIP", f"neither {DATA_DIR_VAR} nor HOME is set")
    fix = (
        f"mkdir -p {data_dir}/capsules {data_dir}/nova && "
        f"sudo chown -R {CONTAINER_UID}:{CONTAINER_GID} {data_dir}"
    )
    missing, not_writable = [], []
    for sub in DATA_SUBDIRS:
        path = data_dir / sub
        try:
            info = os.stat(path)
        except FileNotFoundError:
            missing.append(sub)
            continue
        except OSError as exc:
            return Check("data-dir", "WARN", f"{path} cannot be inspected ({type(exc).__name__})")
        if not stat.S_ISDIR(info.st_mode):
            return Check("data-dir", "FAIL", f"{path} exists and is not a directory", fix)
        if not _writable_by_container(info):
            not_writable.append(f"{sub} (uid {info.st_uid}, mode {stat.S_IMODE(info.st_mode):04o})")
    if missing:
        return Check(
            "data-dir",
            "FAIL",
            f"{data_dir}: missing {', '.join(missing)} (Docker would create them owned by root, "
            f"and the container user, uid {CONTAINER_UID}, could not write them)",
            fix,
        )
    if not_writable:
        return Check(
            "data-dir",
            "WARN",
            f"{data_dir}: uid {CONTAINER_UID} may not be able to write {', '.join(not_writable)} "
            "(fine under rootless Docker or user-namespace remapping)",
            fix,
        )
    return Check(
        "data-dir", "PASS", f"{data_dir}: capsules and nova exist, writable by uid {CONTAINER_UID}"
    )


def _nearest_existing(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        try:
            if candidate.exists():
                return candidate
        except OSError:
            return None
    return None


def check_disk(
    label: str,
    path: Path | None,
    min_free_bytes: int,
    free: Callable[[Path], int | None] = _disk_free,
) -> Check:
    name = f"disk:{label}"
    if path is None:
        return Check(name, "SKIP", "no path to measure")
    existing = _nearest_existing(path)
    available = free(existing) if existing is not None else None
    if available is None:
        return Check(name, "SKIP", f"free space under {path} cannot be measured")
    gib = available / (1 << 30)
    if available < HARD_MIN_FREE_BYTES:
        return Check(name, "FAIL", f"{gib:.1f} GiB free under {existing}", "free disk space first")
    if available < min_free_bytes:
        return Check(
            name,
            "WARN",
            f"{gib:.1f} GiB free under {existing}, below {min_free_bytes / (1 << 30):.0f} GiB",
            "free disk space, or pass --min-free-gib to change the threshold",
        )
    return Check(name, "PASS", f"{gib:.1f} GiB free under {existing}")


#: ``NOVA_MODE`` values the image's entrypoint knows; it defaults to ``dashboard``.
NOVA_MODES = ("dashboard", "server")
#: Settings ``check_auth_tls`` reads. Values are never printed.
_AUTH_TLS_VARS = (
    "NOVA_MODE",
    "NOVA_TLS_ENABLED",
    "NOVA_TLS_CERT_PATH",
    "NOVA_TLS_KEY_PATH",
    "NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
    "NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC",
)
_TLS_FIX = (
    "bind the port to 127.0.0.1 and use an SSH tunnel, or put an authenticating TLS proxy "
    "in front, or set NOVA_TLS_CERT_PATH and NOVA_TLS_KEY_PATH in the service's environment "
    "and mount both files into the container (server mode also needs NOVA_TLS_ENABLED=true)"
)


def _truthy(value: str | None) -> bool:
    """How the server reads a boolean setting (``server/config.py``)."""
    return value is not None and value.lower() in ("1", "true", "yes", "on")


def _is_novafabric(service: Service) -> bool:
    if service.image and "novafabric" in service.image.lower():
        return True
    return any(k == "NOVA_MODE" or k.startswith("NOVAFABRIC_") for k, _ in service.environment)


def _exposure(service: Service, lookup: Callable[[str], str | None]) -> str | None:
    """``"none"``, ``"loopback"`` or ``"beyond"`` for the service's TCP ports; None if unknown."""
    if service.network_mode == "host":
        return "beyond"  # both entrypoint modes bind 0.0.0.0: every host interface
    if service.network_mode not in (None, "", "bridge", "default", "none"):
        return None  # shares another service's or container's network
    seen = "none"
    for raw in service.ports:
        resolved = interpolate(raw, lookup)
        if resolved is None:
            return None
        head = resolved.split("/")[0]
        if ":" not in head and head.isdigit():
            seen = "beyond"  # container port only: Docker publishes it on every interface
            continue
        match = _PORT_RE.match(resolved)
        if not match:
            return None
        if match.group("proto") in ("udp", "sctp"):
            continue
        ip = (match.group("ip") or "").strip("[]")
        try:
            loopback = bool(ip) and ipaddress.ip_address(ip).is_loopback
        except ValueError:
            return None
        if not loopback:
            return "beyond"
        seen = "loopback"
    return seen


def check_auth_tls(services: list[Service], lookup: Callable[[str], str | None]) -> list[Check]:
    """The authentication and TLS posture of each NovaFabric service (#232).

    Mirrors what the image does with these settings: ``deploy/docker/entrypoint.sh``
    runs ``nova serve`` (dashboard mode, the default: admin-token auth always on,
    TLS when ``NOVA_TLS_CERT_PATH``/``NOVA_TLS_KEY_PATH`` are set) or ``nova server
    start`` (``NOVA_MODE=server``: token/OIDC auth unless
    ``NOVAFABRIC_SERVER_INSECURE_NO_AUTH``, which with the container's 0.0.0.0
    bind also needs ``NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC``; TLS with
    ``NOVA_TLS_ENABLED`` and both paths). Values are never printed.
    """
    checks: list[Check] = []
    for service in services:
        if not _is_novafabric(service):
            continue
        label = f"auth-tls:{service.name}"
        found: list[Check] = []
        if service.env_file:
            found.append(
                Check(
                    label,
                    "WARN",
                    f"{service.name}: env_file is not read, so auth and TLS settings there "
                    "are not checked",
                )
            )
        if service.environment_unread:
            found.append(
                Check(
                    label,
                    "WARN",
                    f"{service.name}: environment is in a form this check "
                    "does not read; auth and TLS are not checked",
                )
            )
            checks += found
            continue
        declared = dict(service.environment)
        values: dict[str, str | None] = {}
        unresolved: list[str] = []
        for name in _AUTH_TLS_VARS:
            if name not in declared:
                continue
            raw = declared[name]
            if raw is None:  # pass-through: Compose fills it from the shell or .env
                values[name] = lookup(name)
                continue
            resolved = interpolate(raw, lookup)
            if resolved is None:
                unresolved.append(name)
            else:
                values[name] = resolved
        if unresolved:
            found.append(
                Check(
                    label,
                    "WARN",
                    f"{service.name}: {', '.join(unresolved)} uses a variable this check "
                    "cannot resolve; auth and TLS are not checked",
                )
            )
            checks += found
            continue
        # The entrypoint's exact rule (A81): ``${NOVA_MODE:-dashboard}``, then
        # dashboard or server, compared as is. No trimming or case folding: the
        # image refuses "Server" or a quoted "server " and exits 2, so the check
        # must not pass them. (It used to strip and only warn.)
        mode = values.get("NOVA_MODE") or "dashboard"
        if mode not in NOVA_MODES:
            found.append(
                Check(
                    label,
                    "FAIL",
                    # The entrypoint's message, without the value: this check
                    # never prints a setting's value.
                    f"{service.name}: unknown NOVA_MODE; set it to 'dashboard' or "
                    "'server' (unset means dashboard). The image's entrypoint exits 2 "
                    "on this value, so the container would not start",
                    "set NOVA_MODE to exactly dashboard or server (lower case, no spaces), "
                    "or remove it",
                )
            )
            checks += found
            continue
        exposure = _exposure(service, lookup)
        cert = bool(values.get("NOVA_TLS_CERT_PATH"))
        key = bool(values.get("NOVA_TLS_KEY_PATH"))
        no_auth = _truthy(values.get("NOVAFABRIC_SERVER_INSECURE_NO_AUTH"))
        public_ack = _truthy(values.get("NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC"))
        if mode == "server":
            tls = _truthy(values.get("NOVA_TLS_ENABLED"))
            if tls and not (cert and key):
                found.append(
                    Check(
                        label,
                        "FAIL",
                        f"{service.name}: NOVA_TLS_ENABLED is set without both NOVA_TLS_CERT_PATH "
                        "and NOVA_TLS_KEY_PATH; the server refuses to start",
                        "set both paths, or unset NOVA_TLS_ENABLED",
                    )
                )
            elif not tls and (cert or key):
                found.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: NOVA_TLS_CERT_PATH/NOVA_TLS_KEY_PATH are ignored in "
                        "server mode without NOVA_TLS_ENABLED; it serves plain HTTP",
                        "set NOVA_TLS_ENABLED=true, or remove the paths",
                    )
                )
            if no_auth and not public_ack:
                found.append(
                    Check(
                        label,
                        "FAIL",
                        f"{service.name}: NOVAFABRIC_SERVER_INSECURE_NO_AUTH disables "
                        "authentication, and the server binds 0.0.0.0 in the container, so "
                        "without NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC it refuses to start",
                        "unset NOVAFABRIC_SERVER_INSECURE_NO_AUTH (a local bearer token is "
                        "generated, or configure OIDC)",
                    )
                )
            elif no_auth and exposure == "beyond":
                found.append(
                    Check(
                        label,
                        "FAIL",
                        f"{service.name}: authentication is disabled and the service is "
                        "published beyond loopback: anyone who reaches this host can call the API",
                        "unset NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
                    )
                )
            elif no_auth and exposure is None:
                found.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: authentication is disabled, and where the service is "
                        "published cannot be checked",
                        "unset NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
                    )
                )
            elif no_auth:
                found.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: authentication is disabled; any local user or "
                        "process on this host can call the API",
                        "unset NOVAFABRIC_SERVER_INSECURE_NO_AUTH",
                    )
                )
            auth = "token/OIDC authentication"
        else:
            tls = cert or key
            if tls and not (cert and key):
                found.append(
                    Check(
                        label,
                        "FAIL",
                        f"{service.name}: only one of NOVA_TLS_CERT_PATH and NOVA_TLS_KEY_PATH "
                        "is set; nova serve refuses to start",
                        "set both, or neither",
                    )
                )
            if no_auth or public_ack:
                found.append(
                    Check(
                        label,
                        "WARN",
                        f"{service.name}: NOVAFABRIC_SERVER_* authentication settings have no "
                        "effect in dashboard mode, which always requires its admin token",
                        "remove them, or set NOVA_MODE=server if the REST API is meant",
                    )
                )
            auth = "admin-token authentication"
        if exposure is None:
            found.append(
                Check(
                    label,
                    "WARN",
                    f"{service.name}: a published port or its network_mode uses a form or "
                    "variable this check cannot resolve; exposure is not checked",
                )
            )
        elif exposure == "beyond" and not tls:
            found.append(
                Check(
                    label,
                    "WARN",
                    f"{service.name}: plain HTTP is published beyond loopback, so the bearer "
                    "token crosses the network in clear text",
                    _TLS_FIX,
                )
            )
        if found:
            checks += found
            continue
        where = {
            "none": "no host port",
            "loopback": "loopback only",
            "beyond": "published beyond loopback",
        }[exposure or "none"]
        transport = (
            "TLS (certificate paths are inside the container and not checked here)"
            if tls
            else "plain HTTP"
        )
        checks.append(
            Check(label, "PASS", f"{service.name}: {mode} mode, {auth}, {transport}, {where}")
        )
    return checks


def check_images(services: list[Service]) -> list[Check]:
    checks: list[Check] = []
    for service in services:
        label = f"image:{service.name}"
        ref = service.image
        if not ref:
            if service.build:
                checks.append(
                    Check(label, "PASS", "built locally from this source tree (nothing pulled)")
                )
            else:
                checks.append(Check(label, "WARN", "no image: and no build: this check can read"))
            continue
        if service.build:
            checks.append(Check(label, "PASS", f"built locally from source and tagged {ref}"))
            continue
        if re.search(r"@sha256:[0-9a-f]{64}$", ref):
            checks.append(Check(label, "PASS", f"{ref.split('@')[0]} pinned by digest"))
            continue
        last = ref.rsplit("/", 1)[-1]
        tag = last.split(":", 1)[1] if ":" in last else ""
        if tag in ("", "latest"):
            checks.append(
                Check(
                    label,
                    "WARN",
                    f"{ref} uses {'no tag' if not tag else 'the moving tag latest'}",
                    "pin it as name:tag@sha256:<digest> (the release bundle does)",
                )
            )
        else:
            checks.append(
                Check(
                    label,
                    "WARN",
                    f"{ref} is pinned by tag only; a registry can move a tag",
                    "pin it as name:tag@sha256:<digest> (the release bundle does)",
                )
            )
    return checks


# ── Runner ───────────────────────────────────────────────────────────────────


def check_backup_dir(
    backup_dir: Path | None, max_age_days: float, now: Callable[[], float] = time.time
) -> Check:
    """Is there a place backups go, and how old is the newest one there? Read-only."""
    if backup_dir is None:
        return Check(
            "backup",
            "SKIP",
            "no --backup-dir given, so whether backups exist is not checked",
            "pass --backup-dir with the directory your backups are written to "
            "(docs/ops/backup-restore.md)",
        )
    try:
        info = os.stat(backup_dir)
    except FileNotFoundError:
        return Check("backup", "FAIL", f"{backup_dir} does not exist", f"mkdir -p {backup_dir}")
    except OSError as exc:
        return Check("backup", "WARN", f"{backup_dir} cannot be inspected ({type(exc).__name__})")
    if not stat.S_ISDIR(info.st_mode):
        return Check("backup", "FAIL", f"{backup_dir} exists and is not a directory")
    newest: tuple[float, str] | None = None
    empty = 0
    try:
        with os.scandir(backup_dir) as entries:
            for entry in entries:
                if not entry.name.endswith(BACKUP_SUFFIXES):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_size == 0:  # what a failed dump leaves behind, not a backup
                    empty += 1
                    continue
                # File names are untrusted text: escaped, they can neither break the
                # output encoding nor forge a line or a terminal escape.
                name = ascii(entry.name)[1:-1]
                if newest is None or (info.st_mtime, name) > newest:
                    newest = (info.st_mtime, name)
    except OSError as exc:
        return Check("backup", "WARN", f"{backup_dir} cannot be listed ({type(exc).__name__})")
    writable = os.access(backup_dir, os.W_OK)
    unwritable = "" if writable else "; this user cannot write it"
    ignored = f"; {empty} empty file(s) ignored" if empty else ""
    unwritable += ignored
    unwritable_fix = "" if writable else f"make {backup_dir} writable by the user that runs backups"
    if newest is None:
        return Check(
            "backup",
            "WARN",
            f"{backup_dir}: no backup file yet{unwritable}",
            unwritable_fix
            or "take one before relying on this deployment: "
            "nova backup create -o <dir>/novafabric-$(date +%F).tar.gz",
        )
    current = now()
    if newest[0] > current + BACKUP_FUTURE_SLACK_S:
        return Check(
            "backup",
            "WARN",
            f"{backup_dir}: newest backup {newest[1]} is dated in the future, so how old "
            f"the backups really are cannot be told{unwritable}",
            "check the clock of the host that wrote it, then the file's timestamp",
        )
    age_days = max(0.0, current - newest[0]) / 86400
    if age_days > max_age_days:
        return Check(
            "backup",
            "WARN",
            f"{backup_dir}: newest backup {newest[1]} is {age_days:.1f} days old "
            f"(over {max_age_days:g}){unwritable}",
            unwritable_fix or "take a new backup and schedule it",
        )
    if not writable:
        return Check(
            "backup",
            "WARN",
            f"{backup_dir}: newest backup {newest[1]} is {age_days:.1f} days old{unwritable}",
            unwritable_fix,
        )
    return Check(
        "backup",
        "PASS",
        f"{backup_dir}: newest backup {newest[1]} is {age_days:.1f} days old{ignored}",
    )


def _guard(name: str, fn: Callable[[], list[Check]]) -> list[Check]:
    """A crashing check is a WARN naming the error type, never a traceback."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        return [Check(name, "WARN", f"check crashed ({type(exc).__name__}); not checked")]


def run_preflight(
    compose_file: Path,
    env_file: Path | None = None,
    profiles: Iterable[str] = (),
    data_dir: Path | None = None,
    min_free_gib: float = DEFAULT_MIN_FREE_GIB,
    *,
    backup_dir: Path | None = None,
    max_backup_age_days: float = DEFAULT_MAX_BACKUP_AGE_DAYS,
    environ: Mapping[str, str] | None = None,
    run: Runner | None = None,
    which: Callable[[str], str | None] | None = None,
    probe: Callable[[str, int], int] | None = None,
    free: Callable[[Path], int | None] | None = None,
    now: Callable[[], float] | None = None,
) -> list[Check]:
    """Run every check. The keyword hooks replace the host probes (tests pass fakes)."""
    environ = dict(os.environ) if environ is None else dict(environ)
    run = run or _run
    which = which or shutil.which
    probe = probe or _connect_probe
    free = free or _disk_free
    now = now or time.time
    env_file = env_file if env_file is not None else compose_file.parent / ".env"
    min_free_bytes = int(min_free_gib * (1 << 30))
    results: list[Check] = []

    results.append(check_docker(which))
    daemon: DaemonInfo | None = None
    if results[-1].status == "PASS":
        daemon_check, daemon = check_daemon(run)
        results.append(daemon_check)
        results.append(check_compose_plugin(run))
    else:
        results.append(Check("docker-daemon", "SKIP", "no docker CLI"))
        results.append(Check("compose", "SKIP", "no docker CLI"))
    results.append(check_arch(daemon))

    file_check, model = check_compose_file(compose_file)
    results.append(file_check)
    env_check, env_values = read_env_file(env_file, environ)
    results.append(env_check)

    def lookup(name: str) -> str | None:
        return environ[name] if name in environ else env_values.get(name)

    if model is not None:
        profile_list = list(profiles) or [
            p.strip() for p in (lookup("COMPOSE_PROFILES") or "").split(",") if p.strip()
        ]
        services = active_services(model, profile_list)
        try:
            in_source_tree = compose_file.resolve() == DEFAULT_COMPOSE_FILE.resolve()
        except OSError:
            in_source_tree = False
        fix_hint = (
            "run python3 scripts/compose_bootstrap.py"
            if in_source_tree
            else "set it in .env (mode 0600), as the bundle README shows"
        )
        results += _guard("secrets", lambda: check_secrets(model, env_values, environ, fix_hint))
        results += _guard("ports", lambda: check_ports(services, lookup, probe))
        results += _guard("images", lambda: check_images(services))
        results += _guard("auth-tls", lambda: check_auth_tls(services, lookup))

    unknown_data_dir = (
        data_dir is None
        and DATA_DIR_VAR not in environ
        and DATA_DIR_VAR in env_values
        and env_values[DATA_DIR_VAR] is None
    )
    if unknown_data_dir:
        results.append(
            Check(
                "data-dir",
                "SKIP",
                f"{DATA_DIR_VAR} in .env refers to a variable this check cannot resolve; "
                "pass --data-dir",
            )
        )
    else:
        resolved_data = resolve_data_dir(lookup, data_dir)
        results += _guard("data-dir", lambda: [check_data_dir(resolved_data)])
        results += _guard("disk", lambda: [check_disk("data", resolved_data, min_free_bytes, free)])
    docker_root = Path(daemon.root_dir) if daemon and daemon.root_dir else None
    if docker_root is not None:
        results += _guard(
            "disk", lambda: [check_disk("docker-root", docker_root, min_free_bytes, free)]
        )
    results += _guard("backup", lambda: [check_backup_dir(backup_dir, max_backup_age_days, now)])
    if backup_dir is not None and results[-1].status != "FAIL":
        results += _guard("disk", lambda: [check_disk("backup", backup_dir, min_free_bytes, free)])
    return results


def render(results: list[Check]) -> str:
    width = max((len(r.name) for r in results), default=0)
    lines = ["Compose deployment preflight (read-only)"]
    for r in results:
        lines.append(f"{r.status:<4}  {r.name:<{width}}  {r.detail}")
        if r.fix:
            lines.append(f"{'':<4}  {'':<{width}}  fix: {r.fix}")
    counts = {s: sum(1 for r in results if r.status == s) for s in ("PASS", "WARN", "FAIL", "SKIP")}
    lines.append("")
    lines.append(
        f"  {counts['PASS']} pass, {counts['WARN']} warn, {counts['FAIL']} fail, "
        f"{counts['SKIP']} skip"
    )
    # A path that is not valid UTF-8 (an operator's --backup-dir or --data-dir) reaches
    # here as lone surrogates; escape them so printing can never raise.
    return "\n".join(lines).encode("utf-8", "backslashreplace").decode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only preflight for the single-host Docker Compose deployment. "
            "Changes nothing, contacts nothing but the local Docker daemon, never prints a "
            "secret. Exit 1 if any check FAILs."
        )
    )
    parser.add_argument(
        "--compose-file",
        type=Path,
        default=DEFAULT_COMPOSE_FILE,
        help=f"compose file to check (default: {DEFAULT_COMPOSE_FILE})",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="env file Compose reads (default: .env next to the compose file)",
    )
    parser.add_argument(
        "--profile",
        action="append",
        default=[],
        help="Compose profile to include, repeatable (default: COMPOSE_PROFILES, else none)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="host data directory (default: NOVA_DATA_DIR, else $HOME/novafabric-data)",
    )
    parser.add_argument(
        "--min-free-gib",
        type=float,
        default=DEFAULT_MIN_FREE_GIB,
        help=f"WARN below this much free disk (default {DEFAULT_MIN_FREE_GIB:g}; FAIL below 1)",
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=None,
        help="directory backups are written to: check it exists and how old its newest "
        "backup is (default: not checked)",
    )
    parser.add_argument(
        "--max-backup-age-days",
        type=float,
        default=DEFAULT_MAX_BACKUP_AGE_DAYS,
        help=f"WARN when the newest backup is older (default {DEFAULT_MAX_BACKUP_AGE_DAYS:g})",
    )
    parser.add_argument("--json", action="store_true", help="print the results as JSON")
    args = parser.parse_args(argv)
    if args.min_free_gib < 0:
        parser.error("--min-free-gib must not be negative")
    if args.max_backup_age_days < 0:
        parser.error("--max-backup-age-days must not be negative")

    results = run_preflight(
        args.compose_file,
        args.env_file,
        args.profile,
        args.data_dir,
        args.min_free_gib,
        backup_dir=args.backup_dir,
        max_backup_age_days=args.max_backup_age_days,
    )
    failed = any(r.status == "FAIL" for r in results)
    if args.json:
        print(
            json.dumps(
                {"ok": not failed, "checks": [asdict(r) for r in results]},
                indent=2,
            )
        )
    else:
        print(render(results))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
