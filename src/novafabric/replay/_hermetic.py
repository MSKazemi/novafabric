"""Opt-in hermetic mocked replay: ``nova replay --hermetic`` (ADR-0322, experimental).

The replayed command -- and every process it starts -- runs under bubblewrap
(``bwrap``, an optional system program, never a Python dependency) with:

* **network**: a private network namespace holding only its own loopback (``lo``
  up); nothing outside the sandbox is reachable, host loopback services included.
  Served model/tool calls are unaffected: they are answered in-process, with no
  socket;
* **filesystem**: the host tree bound read-only; ``/run``, ``/tmp``, ``/var/tmp``
  and ``$XDG_RUNTIME_DIR`` masked with empty tmpfs (host Unix sockets such as the
  Docker and D-Bus sockets live there); writable -- bound read-write after the
  masks -- are exactly the replayed process's working directory (under
  ``nova replay`` a private copy of it, see below) and a temporary directory
  holding the replay's dispatcher
  queues and event log (never the result directory). A writable
  directory that would undo the read-only host or a mask (``/``, a masked
  directory or one of its ancestors, or anything under ``/run`` /
  ``$XDG_RUNTIME_DIR``) is refused (``check: writable-path``), and so is a
  working directory a capsule records unless the replay is run from it. There is
  no flag to add more;
* **processes**: new pid/ipc/uts/user namespaces, ``--disable-userns`` (no nested
  namespace from inside), ``--new-session``, ``--die-with-parent``;
* **environment**: variables naming host sockets (``SSH_AUTH_SOCK``,
  ``DBUS_SESSION_BUS_ADDRESS``, ``DOCKER_HOST``) are not passed in.

A **server replay** reads less: instead of the host tree, bwrap's empty root gets
only the system programs and libraries (:data:`SERVER_SYSTEM_PATHS`), the server's
own Python installation and ``novafabric`` package (:func:`server_read_paths`) and
the two writable directories; the rest of the root is read-only and empty.
:func:`confine_reads` refuses it (``check: readable-path``) where that list would
still hold the server's capsule store, state, configuration or working directory.
Its environment is built from a fixed list (:func:`server_env`), not inherited.
``nova replay --hermetic`` is not narrowed: it reads what its user can read and
keeps that user's environment, the host socket variables aside.

No silent downgrade: if bwrap is missing, the platform is not Linux, or a
preflight ``bwrap <same args> -- true`` fails (an AppArmor userns restriction,
``kernel.unprivileged_userns_clone=0``, a container seccomp profile), the replay is
refused with ``error.type: HermeticUnavailable`` (exit 5) before anything runs.

A second backend, **Landlock + seccomp** (``_landlock_exec.py``, ADR-0322
amendment), needs no user namespace -- stock Ubuntu 24.04 restricts those
(``kernel.apparmor_restrict_unprivileged_userns=1``), so bwrap cannot start there.
``--hermetic`` (``--hermetic-backend auto``) tries bwrap's preflight, then
Landlock's; the result's ``hermetic.mechanism`` names the one used and
``enforced`` / ``not_enforced`` list what it does and does not guarantee -- the two
differ (Landlock denies TCP to loopback too and cannot hide ``/tmp`` or ``/run``
from reads), so the choice is reported, never silent. ``--hermetic-backend
bwrap|landlock`` names one; it alone is tried. Neither available: refused
(``check: no-backend``, with every attempt).

Under bwrap, ``strace`` outside the sandbox counts the refused ``connect()`` calls
(ADR-0367; a blocked UDP ``sendto`` is not counted). Without it, and under Landlock,
``counting`` is ``"none"`` and the count ``null``, never 0.

``nova replay --hermetic`` gives the command a private copy of the working directory
(``_workspace.py``): writes there are discarded and the caller's directory is never
written. A server replay has its own throw-away job directory and makes no copy. Under
bwrap a Unix socket under a path that
stays visible (for example in ``$HOME`` or the working directory) remains connectable.
"""

from __future__ import annotations

import json
import logging
import os
import platform as _platform
import re
import shutil
import site
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import novafabric
from novafabric.replay import _landlock_exec

logger = logging.getLogger(__name__)

#: Exit status of ``nova replay --hermetic`` when the sandbox cannot be set up
#: (1-4 and 124 are taken, ``cli/replay.py``).
EXIT_HERMETIC_UNAVAILABLE = 5

MECHANISM = "bwrap"
LANDLOCK = "landlock"

#: ``--hermetic-backend`` values: ``auto`` tries bwrap, then Landlock.
BACKENDS: tuple[str, ...] = ("auto", MECHANISM, LANDLOCK)

#: Namespaces and process controls, in the order bwrap receives them.
NAMESPACE_ARGS: tuple[str, ...] = (
    "--unshare-user", "--unshare-net", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
    "--disable-userns", "--new-session", "--die-with-parent",
)

#: Directories masked with an empty tmpfs: where host Unix sockets live.
MASKED_DIRS: tuple[str, ...] = ("/run", "/tmp", "/var/tmp")

#: Environment variables naming host sockets: not passed into the sandbox.
HOST_SOCKET_ENV: tuple[str, ...] = ("SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "DOCKER_HOST")

#: What a server replay may read besides its own Python installation: programs, shared
#: libraries, the loader's configuration, time zones and local host names. Not ``/etc``,
#: ``/var``, ``/home``, ``/opt``, ``/srv``, ``/sys`` or the rest of ``/usr``.
SERVER_SYSTEM_PATHS: tuple[str, ...] = (
    "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/lib32", "/usr/lib64", "/usr/libx32",
    "/usr/libexec", "/usr/local/bin", "/usr/local/lib", "/usr/local/lib64",
    "/usr/share/zoneinfo", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32",
    "/etc/alternatives", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
    "/etc/localtime", "/etc/nsswitch.conf", "/etc/hosts",
)

#: The variables of a server's own environment that its replayed command is given:
#: where programs and libraries are, and how to read text and time. The rest of a
#: service's environment -- credentials above all -- is left out.
SERVER_ENV_PASSED: tuple[str, ...] = (
    "PATH", "LANG", "LANGUAGE", "LC_ALL", "LC_COLLATE", "LC_CTYPE", "LC_MESSAGES",
    "LC_MONETARY", "LC_NUMERIC", "LC_TIME", "TZ", "LD_LIBRARY_PATH", "PYTHONPATH",
)

#: The parts of an installation an interpreter needs. Never the whole prefix:
#: ``/usr/local`` or a virtual environment can hold configuration and data beside them.
_PREFIX_PARTS: tuple[str, ...] = ("bin", "lib", "lib64", "pyvenv.cfg")

#: Most links followed from the interpreter to its file.
_MAX_LINKS = 16

#: Seconds the preflight ``bwrap ... -- true`` may take.
PREFLIGHT_TIMEOUT_S = 20

#: Most characters of a failed preflight's stderr kept on the error.
_STDERR_CAP = 2000

_VERSION = re.compile(r"(\d+(?:\.\d+)+)")


class HermeticUnavailableError(Exception):
    """``--hermetic`` was asked for and the sandbox cannot be set up here.

    Raised before anything runs; the engine records ``status: aborted`` with
    ``error.type: HermeticUnavailable`` and the failed ``check``
    (``platform`` / ``bwrap-missing`` / ``preflight``). The replay never runs
    un-isolated under a hermetic label.
    """

    error_type = "HermeticUnavailable"
    exit_code = EXIT_HERMETIC_UNAVAILABLE

    def __init__(
        self,
        check: str,
        message: str,
        stderr: str | None = None,
        *,
        mechanism: str | None = None,
        attempts: Sequence[HermeticUnavailableError] = (),
    ) -> None:
        super().__init__(message)
        self.check = check
        self.stderr = stderr
        self.mechanism = mechanism
        self.attempts = tuple(attempts)

    def as_error(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.error_type, "message": str(self), "check": self.check}
        if self.mechanism:
            out["mechanism"] = self.mechanism
        if self.stderr:
            out["stderr"] = self.stderr
        if self.attempts:
            out["attempts"] = [
                {"mechanism": a.mechanism, "check": a.check, "message": str(a)}
                for a in self.attempts
            ]
        return out


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _masked_dirs(runtime_dir: str | None, is_dir: Callable[[str], bool]) -> list[str]:
    masked = [d for d in MASKED_DIRS if is_dir(d)]
    if runtime_dir and not any(_under(runtime_dir, d) for d in masked) and is_dir(runtime_dir):
        masked.append(runtime_dir)
    return masked


def check_writable(
    paths: Sequence[Path],
    *,
    runtime_dir: str | None,
    is_dir: Callable[[str], bool] = os.path.isdir,
) -> None:
    """Refuse a writable directory that would undo the read-only host or a mask.

    ``/`` would make the host writable; a masked directory or an ancestor of one
    (``/tmp``, ``/var``, ``/run/user``) would bring its host sockets back. Raised
    before anything runs, never silently narrowed.
    """
    masked = _masked_dirs(runtime_dir, is_dir)
    # Socket directories: nothing under them is ever made visible again.
    socket_roots = [d for d in ("/run", runtime_dir) if d]
    for path in paths:
        norm = os.path.normpath(str(path))
        clashes = [d for d in masked if _under(d, norm)]
        clashes += [d for d in socket_roots if _under(norm, d) and d not in clashes]
        if norm == "/" or clashes:
            what = "the host root" if norm == "/" else f"{', '.join(clashes)} (masked)"
            raise _refusal(
                "writable-path",
                f"the directory it must make writable, {norm}, would expose {what}; "
                "run the replay from the workload's own directory",
            )


#: Why bubblewrap is unusable, by the preflight's failed ``check``.
_BWRAP_UNUSABLE: Mapping[str, str] = {
    "platform": "this host is not Linux",
    "bwrap-missing": "it is not installed (not on PATH)",
    "preflight": "it cannot start on this host (see stderr; usually unprivileged "
    "user namespaces are denied)",
}


def read_only_host_required(cause: HermeticUnavailableError) -> HermeticUnavailableError:
    """The refusal of a server replay where bubblewrap cannot be used."""
    reason = _BWRAP_UNUSABLE.get(cause.check, "it cannot be used here")
    return HermeticUnavailableError(
        cause.check,
        "a server replay runs only under bubblewrap (`bwrap`), which keeps the host "
        f"file system read-only, and {reason}. Landlock is not used for it: it does not "
        "block changes to permissions, ownership or timestamps. Nothing was run. Give "
        "the server host bubblewrap with unprivileged user namespaces, or run `nova "
        "replay` where the command may run.",
        cause.stderr,
        mechanism=MECHANISM,
    )


def check_recorded_directory(recorded: Path, *, invoking: Path) -> None:
    """Refuse a capsule's recorded working directory unless the replay is run from it.

    The value comes from the capsule, so it never chooses by itself what the
    replayed command may write. Raised before anything runs.
    """
    if recorded.resolve() != invoking.resolve():
        raise HermeticUnavailableError(
            "writable-path",
            f"--hermetic cannot isolate this replay: the capsule records the working "
            f"directory {recorded}, which would become writable, and it is accepted only "
            "when the replay is run from it. Nothing was run. Run the replay from that "
            "directory if the command may write there, or without --hermetic.",
        )


def _interpreter_prefixes(executable: str) -> list[str]:
    """The installation of every name *executable* is reached by, link by link."""
    out: list[str] = []
    path = os.path.abspath(executable)
    for _ in range(_MAX_LINKS):
        for name in (path, os.path.realpath(path)):
            if os.path.basename(os.path.dirname(name)) == "bin":
                out.append(os.path.dirname(os.path.dirname(name)))
        if not os.path.islink(path):
            break
        path = os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))
    return out


def _user_site_of(package: str) -> str | None:
    """The per-user ``site-packages`` when ``novafabric`` is installed in it."""
    user_site = site.getusersitepackages() if site.ENABLE_USER_SITE else None
    return user_site if user_site and _under(package, user_site) else None


def server_env(
    environ: Mapping[str, str], home: Path, *, package_dir: Path | None = None
) -> dict[str, str]:
    """The environment of a server replay's command before the replay adds its own
    variables: :data:`SERVER_ENV_PASSED` from *environ* and *home* (the job's directory)
    as ``HOME``. Neither the capsule nor the request can add to it."""
    env = {name: environ[name] for name in SERVER_ENV_PASSED if name in environ}
    env["HOME"] = str(home)
    if _user_site_of(str(package_dir or Path(novafabric.__file__).parent)):
        env["PYTHONUSERBASE"] = site.getuserbase()  # ``HOME`` no longer leads there
    return env


def server_read_paths(
    *,
    executable: str | None = None,
    prefixes: Sequence[str] | None = None,
    package_dir: Path | None = None,
) -> tuple[Path, ...]:
    """What a server replay's command may read: :data:`SERVER_SYSTEM_PATHS`, this
    interpreter's installation and the ``novafabric`` package (an editable install is
    outside the installation). Nothing here comes from a capsule."""
    executable = executable or sys.executable
    if prefixes is None:
        prefixes = (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix)
    package = str(package_dir or Path(novafabric.__file__).parent)
    installations = [*prefixes, *_interpreter_prefixes(executable)]
    installations += [os.path.realpath(prefix) for prefix in installations]
    paths = [*SERVER_SYSTEM_PATHS, package]
    paths += [os.path.join(prefix, part) for prefix in installations for part in _PREFIX_PARTS]
    user_site = _user_site_of(package)
    if user_site:
        paths.append(user_site)
    # Sorted, so a directory is bound before anything inside it.
    return tuple(Path(p) for p in sorted(set(paths)) if os.path.exists(p))


def _server_state_paths() -> list[str]:
    """Where this process keeps state, configuration and keys: its working directory,
    NovaFabric's default directories and every path a ``NOVAFABRIC_*`` or ``NOVA_*``
    variable names."""
    paths = [os.getcwd()]
    paths += [os.path.expanduser(p) for p in ("~/.novafabric", "~/.config/novafabric")]
    for name, value in os.environ.items():
        if name.startswith(("NOVAFABRIC_", "NOVA_")):
            paths += [
                os.path.expanduser(part)
                for part in value.split(os.pathsep)
                if os.sep in part and "://" not in value
            ]
    return paths


def confine_reads(
    sandbox: Sandbox,
    *,
    protected: Sequence[Path],
    readable: Sequence[Path] | None = None,
) -> HermeticSandbox:
    """*sandbox* narrowed to *readable* (default :func:`server_read_paths`), or refused
    (``check: readable-path``) where that would still show a *protected* path or one of
    the server's own (:func:`_server_state_paths`). Only bubblewrap can do this."""
    readable = server_read_paths() if readable is None else readable
    if not isinstance(sandbox, HermeticSandbox):
        raise _unconfinable("sandbox", "the sandbox cannot limit what is read")
    for kept in [*(str(p) for p in protected), *_server_state_paths()]:
        for root in readable:
            if _under(os.path.abspath(kept), os.path.abspath(root)) or _under(
                os.path.realpath(kept), os.path.realpath(root)
            ):
                # The caller is a tenant: the paths go to the server's log only.
                logger.warning("server replay refused: %s is inside %s, which the "
                               "replayed command must read", kept, root)
                raise _unconfinable(
                    "readable-path",
                    "the server's capsule store, state, configuration, key or working "
                    "directory lies inside a directory the replayed command must read "
                    "(the server's Python installation or the system libraries); the "
                    "server log names both",
                )
    return replace(sandbox, readable=tuple(readable))


def _unconfinable(check: str, detail: str) -> HermeticUnavailableError:
    return HermeticUnavailableError(
        check,
        f"a server replay cannot be isolated here: {detail}. Nothing was run.",
        mechanism=MECHANISM,
    )


#: The project's NovaFabric directory. A later run there loads the masking config in
#: it, and with that the modules it names, so a replayed command must not write it.
_PROJECT_DIR = ".novafabric"


def check_project_dir(sandbox: Sandbox, cwd: Path) -> None:
    """Refuse a ``.novafabric`` that a read-only bind cannot hold: a link or a file
    in a writable directory can be replaced."""
    project = cwd / _PROJECT_DIR
    if isinstance(sandbox, HermeticSandbox) and os.path.lexists(project):
        if project.is_symlink() or not project.is_dir():
            raise _refusal(
                "writable-path",
                f"{project} is not a plain directory, so it cannot be kept read-only",
                mechanism=MECHANISM,
            )


@contextmanager
def project_dir_held(sandbox: Sandbox, cwd: Path) -> Iterator[Sandbox]:
    """*sandbox* with ``cwd/.novafabric`` read-only (bubblewrap only: Landlock cannot
    take write access back under a writable directory). A missing one is made for
    the run, so that the command cannot create it, and removed after it."""
    if not isinstance(sandbox, HermeticSandbox):
        yield sandbox
        return
    project = cwd.resolve() / _PROJECT_DIR
    created = False
    try:
        project.mkdir()
        created = True
    except FileExistsError:
        pass
    except OSError:  # the command, as this user, cannot create it either
        logger.debug("hermetic: %s cannot be created", project, exc_info=True)
    try:
        yield replace(sandbox, read_only=(project,)) if project.is_dir() else sandbox
    finally:
        if created:
            with suppress(OSError):
                project.rmdir()


def build_argv(
    bwrap: str,
    command: Sequence[str],
    *,
    writable: Sequence[Path],
    cwd: Path,
    runtime_dir: str | None,
    is_dir: Callable[[str], bool] = os.path.isdir,
    readable: Sequence[Path] | None = None,
    sources: Mapping[Path, Path] | None = None,
    read_only: Sequence[Path] = (),
) -> list[str]:
    """The ``bwrap`` command line that runs *command* hermetically (pure).

    With *readable*, the sandbox's root is empty and holds only those paths (and the
    *writable* ones) instead of the whole host, and is read-only. A *writable* path in
    *sources* is bound from its source (the private copy), never from itself. *read_only* paths
    stay so inside a writable directory.
    """
    host = ["--ro-bind", "/", "/"] if readable is None else []
    argv = [bwrap, *NAMESPACE_ARGS, *host, "--dev", "/dev", "--proc", "/proc"]
    for directory in _masked_dirs(runtime_dir, is_dir):
        argv += ["--tmpfs", directory]
    # After the masks, so a listed or writable dir under a masked /tmp is visible again.
    for path in readable or ():
        argv += ["--ro-bind", str(path), str(path)]
    for path in writable:
        argv += ["--bind", str((sources or {}).get(path, path)), str(path)]
    for path in read_only:  # after the writable binds, which would cover them
        argv += ["--ro-bind", str(path), str(path)]
    if readable is not None:
        argv += ["--remount-ro", "/"]  # last: the mount points above are made in it
    argv += ["--chdir", str(cwd), "--", *command]
    return argv


def _log_root(writable: Sequence[Path]) -> str | None:
    """A temp directory no writable bind covers, so the workload cannot reach strace's
    log there (``--ro-bind`` or masked inside the sandbox); None if there is none."""
    roots = [os.path.realpath(path) for path in writable]
    for candidate in (tempfile.gettempdir(), "/tmp", "/var/tmp", "/dev/shm"):
        real = os.path.realpath(candidate)
        if os.access(real, os.W_OK) and not any(_under(real, root) for root in roots):
            return real
    return None


def sandbox_env(env: Mapping[str, str]) -> dict[str, str]:
    """*env* without the variables that name host sockets (a new dict)."""
    return {k: v for k, v in env.items() if k not in HOST_SOCKET_ENV}


@dataclass(frozen=True)
class HermeticSandbox:
    """A preflighted bwrap: wraps a command and describes the isolation."""

    bwrap: str
    version: str | None
    #: What the command may read (:func:`confine_reads`); ``None``: the whole host.
    readable: tuple[Path, ...] | None = None
    #: Held read-only inside a writable directory (:func:`project_dir_held`).
    read_only: tuple[Path, ...] = ()

    def wrap(
        self, command: Sequence[str], *, writable: Sequence[Path], cwd: Path,
        sources: Mapping[Path, Path] | None = None,
    ) -> list[str]:
        return build_argv(
            self.bwrap, command, writable=writable, cwd=cwd,
            runtime_dir=os.environ.get("XDG_RUNTIME_DIR"), readable=self.readable,
            sources=sources,
            read_only=self.read_only,
        )

    @property
    def mechanism(self) -> str:
        return MECHANISM

    def environment(self, env: Mapping[str, str], tmp_dir: Path) -> dict[str, str]:
        """The replayed process's environment (``/tmp`` is an empty writable tmpfs)."""
        del tmp_dir
        return sandbox_env(env)

    def trace_connects(
        self,
        command: list[str],
        *,
        writable: Sequence[Path],
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., Any] = subprocess.run,
    ) -> ConnectTrace:
        """*command* (wrapped with these *writable* dirs) under strace (ADR-0367) -- or
        unchanged, with nothing counted, when strace is missing or cannot trace this
        sandbox (ptrace denied: it would exit 1 and run nothing), or when every temp
        directory is writable inside it. The log is kept outside all of them."""
        strace = which("strace")
        root = _log_root(writable)
        if strace is None or root is None:
            return ConnectTrace(command)
        log_dir = tempfile.TemporaryDirectory(prefix="nf_strace_", dir=root)
        log = Path(log_dir.name) / "connects.strace"
        prefix = [
            *die_with_parent_prefix(os.getpid()),  # strace is bwrap's parent
            *strace_prefix(strace, log),
        ]
        probe = [*prefix, *self.wrap(["true"], writable=[], cwd=Path("/"))]
        try:
            proc = run(probe, capture_output=True, text=True, timeout=PREFLIGHT_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            return ConnectTrace(command)
        if proc.returncode != 0:
            return ConnectTrace(command)
        log.unlink(missing_ok=True)  # no log after the run means not measured
        return ConnectTrace([*prefix, *command], log_dir)

    def label(self) -> str:
        return f"bwrap {self.version or '(version unknown)'}"

    def describe(
        self,
        writable: Sequence[tuple[str, Path]] = (),
        *,
        connections_blocked: int | None = None,
    ) -> dict[str, Any]:
        """The result's ``hermetic`` block (ADR-0322 D8, slice 1); *writable* is
        ``(role, path)`` for each directory bound read-write. *connections_blocked* is
        the count strace logged (ADR-0367); None when strace did not run."""
        return _block(
            MECHANISM, {"bwrap_version": self.version}, writable,
            enforced=[(control, MECHANISM) for control in BWRAP_ENFORCED],
            not_enforced=list(BWRAP_NOT_ENFORCED),
            connections_blocked=connections_blocked,
        )


#: What each backend enforces, as stable control names (the result's
#: ``enforced`` / ``not_enforced``; docs/architecture/replay-modes.md explains each).
BWRAP_ENFORCED: tuple[str, ...] = (
    "network.tcp", "network.udp", "network.other_inet", "network.unix_abstract",
    "filesystem.write", "filesystem.read_hidden_dirs", "processes.signal",
    "processes.ptrace", "processes.lifetime",
)
#: A Unix socket under a path that stays visible ($HOME, the working directory).
BWRAP_NOT_ENFORCED: tuple[str, ...] = ("network.unix_visible_paths",)

#: Landlock + seccomp, by the mechanism that enforces each (ABI >= 6 adds signals).
LANDLOCK_ENFORCED: tuple[tuple[str, str], ...] = (
    ("network.tcp", LANDLOCK),  # bind and connect, every address, loopback included
    ("network.udp", "seccomp"),
    ("network.other_inet", "seccomp"),  # raw, ICMP, SCTP, MPTCP; listen(); TFO; io_uring
    ("network.unix", "seccomp"),  # socket(AF_UNIX): pathname and abstract
    ("filesystem.write", LANDLOCK),
    ("processes.ptrace", LANDLOCK),
)
#: Host /tmp, /run, /var/tmp stay readable (Landlock only allows; it cannot mask);
#: permissions, ownership, timestamps and extended attributes of any file the user
#: owns can still be changed (Landlock has no right for them and the filter allows the
#: calls); an orphaned grandchild may outlive the replay (no pid namespace).
LANDLOCK_NOT_ENFORCED: tuple[str, ...] = (
    "filesystem.read_hidden_dirs", "filesystem.metadata", "processes.lifetime",
)


#: An IPv4/IPv6 connect() line the sandbox refused, as strace prints it with
#: ``-e status=failed`` (an optional pid prefix is allowed). Only these errnos:
#: EINPROGRESS is an attempt still under way, ECONNREFUSED an empty port. Anchored, so
#: a unix socket path cannot spell a counted line.
_REFUSED_CONNECT = re.compile(
    r"^(?:\d+\s+)?connect\(\d+, \{sa_family=AF_INET6?[,}].*\) = -1 "
    r"(?:ENETUNREACH|EHOSTUNREACH|EACCES|EPERM)\b"
)


def strace_prefix(strace: str, log: Path) -> list[str]:
    """The strace command that runs *outside* the sandbox and logs failed connects (ADR-0367)."""
    return [
        strace, "-f", "-qq", "--seccomp-bpf",
        "-e", "trace=connect", "-e", "status=failed",
        "-o", str(log), "--",
    ]


#: PR_SET_PDEATHSIG (1) = SIGKILL, then exec. The setting survives the exec, so the
#: program -- strace, bwrap's parent -- dies with the nova process that started it, as
#: bwrap alone did (``--die-with-parent``). Exits at once if nova is already gone.
_DIE_WITH_PARENT = (
    "import ctypes, os, signal, sys\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "if libc.prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != int(sys.argv[1]):\n"
    "    sys.exit(126)\n"
    "os.execv(sys.argv[2], sys.argv[2:])\n"
)


def die_with_parent_prefix(parent: int) -> list[str]:
    """Run what follows so that it is killed when process *parent* dies (Linux)."""
    return [sys.executable, "-I", "-S", "-c", _DIE_WITH_PARENT, str(parent)]


def count_refused_connects(log_text: str) -> int:
    """How many refused IPv4/IPv6 connect() attempts a strace log records (ADR-0367)."""
    return sum(1 for line in log_text.splitlines() if _REFUSED_CONNECT.search(line))


@dataclass(frozen=True)
class ConnectTrace:
    """The command to run and, when strace wraps it, the log it is counted from."""

    command: list[str]
    log_dir: tempfile.TemporaryDirectory[str] | None = None

    def blocked(self) -> int | None:
        """The refused connects logged, then the log is removed; None (not measured,
        never 0) without a log."""
        if self.log_dir is None:
            return None
        with self.log_dir as directory:
            log = Path(directory) / "connects.strace"
            if not log.is_file():
                return None
            return count_refused_connects(log.read_text(errors="replace"))


def _block(
    mechanism: str,
    extra: Mapping[str, Any],
    writable: Sequence[tuple[str, Path]],
    *,
    enforced: Sequence[tuple[str, str]],
    not_enforced: Sequence[str],
    connections_blocked: int | None = None,
) -> dict[str, Any]:
    return {
        "enabled": True,
        "mechanism": mechanism,
        **extra,
        "network": "none",
        "filesystem": "read-only",
        "writable_paths": [{"role": role, "path": str(path)} for role, path in writable],
        "enforced": [{"control": control, "by": by} for control, by in enforced],
        "not_enforced": list(not_enforced),
        # Counted from outside the process only when strace ran (ADR-0367); otherwise
        # not measured is null, never 0.
        "counting": "none" if connections_blocked is None else "strace",
        "connections_blocked": connections_blocked,
        "unix_connects_outside": None,
        "writes_blocked": None,
    }


@dataclass(frozen=True)
class LandlockSandbox:
    """A preflighted Landlock + seccomp launcher (no user namespace needed)."""

    python: str
    launcher: str
    abi: int

    @property
    def mechanism(self) -> str:
        return LANDLOCK

    def wrap(
        self, command: Sequence[str], *, writable: Sequence[Path], cwd: Path,
        sources: Mapping[Path, Path] | None = None,
    ) -> list[str]:
        """``python -I -S _landlock_exec.py --write D... --chdir CWD -- CMD`` (pure).

        Landlock cannot mount: a path in *sources* is replaced by its source, both as
        a writable directory and as *cwd*, and stays read-only itself."""
        replaced = sources or {}
        argv = [self.python, "-I", "-S", self.launcher]
        for path in writable:
            argv += ["--write", str(replaced.get(path, path))]
        return [*argv, "--chdir", str(replaced.get(cwd, cwd)), "--", *command]

    def environment(self, env: Mapping[str, str], tmp_dir: Path) -> dict[str, str]:
        """Host socket variables dropped; ``TMPDIR`` inside the writable temp dir
        (Landlock cannot give the tree a private writable ``/tmp``)."""
        out = sandbox_env(env)
        tmp = tmp_dir / "tmp"
        tmp.mkdir(exist_ok=True)
        out["TMPDIR"] = str(tmp)
        return out

    def label(self) -> str:
        return f"landlock ABI {self.abi} + seccomp"

    def describe(self, writable: Sequence[tuple[str, Path]] = ()) -> dict[str, Any]:
        enforced = list(LANDLOCK_ENFORCED)
        not_enforced = list(LANDLOCK_NOT_ENFORCED)
        if self.abi >= 6:  # LANDLOCK_SCOPE_SIGNAL
            enforced.append(("processes.signal", LANDLOCK))
        else:
            not_enforced.append("processes.signal")
        return _block(LANDLOCK, {"landlock_abi": self.abi}, writable,
                      enforced=enforced, not_enforced=not_enforced)


#: Either backend: ``wrap``, ``environment``, ``describe``, ``label``, ``mechanism``.
Sandbox = HermeticSandbox | LandlockSandbox


def _refusal(
    check: str, detail: str, stderr: str | None = None, *, mechanism: str | None = None
) -> HermeticUnavailableError:
    return HermeticUnavailableError(
        check,
        f"--hermetic cannot isolate this replay: {detail}. Nothing was run; the replay "
        "is never run without isolation under --hermetic (ADR-0322). Run it without "
        "--hermetic to replay un-isolated, or on a host that permits unprivileged "
        "user namespaces (an administrator decision; on Ubuntu, the distribution's "
        "AppArmor profile route) or has Landlock ABI >= 4 (Linux >= 6.7).",
        stderr,
        mechanism=mechanism,
    )


def preflight(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., Any] = subprocess.run,
    platform: str | None = None,
) -> HermeticSandbox:
    """Check that the sandbox can be built here, or raise
    :class:`HermeticUnavailableError` naming the failed check."""
    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux"):
        raise _refusal("platform", f"hermetic replay needs Linux namespaces (this is {platform})",
                       mechanism=MECHANISM)
    bwrap = which(MECHANISM)
    if bwrap is None:
        raise _refusal("bwrap-missing", "bubblewrap (`bwrap`) is not on PATH",
                       mechanism=MECHANISM)
    probe = build_argv(
        bwrap, ["true"], writable=[], cwd=Path("/"),
        runtime_dir=os.environ.get("XDG_RUNTIME_DIR"),
    )
    try:
        proc = run(probe, capture_output=True, text=True, timeout=PREFLIGHT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise _refusal("preflight", f"the preflight `bwrap ... -- true` could not run ({exc})",
                       mechanism=MECHANISM) from exc
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()[:_STDERR_CAP] or None
        raise _refusal(
            "preflight",
            f"the preflight `bwrap ... -- true` exited {proc.returncode}"
            + (f" ({stderr.splitlines()[0]})" if stderr else ""),
            stderr,
            mechanism=MECHANISM,
        )
    version: str | None = None
    try:
        out = run([bwrap, "--version"], capture_output=True, text=True,
                  timeout=PREFLIGHT_TIMEOUT_S)
        match = _VERSION.search(out.stdout or "")
        version = match.group(1) if match else None
    except (OSError, subprocess.SubprocessError):
        version = None
    return HermeticSandbox(bwrap=bwrap, version=version)


def landlock_preflight(
    *,
    probe_abi: Callable[[], int] | None = None,
    run: Callable[..., Any] = subprocess.run,
    platform: str | None = None,
    machine: str | None = None,
    python: str | None = None,
) -> LandlockSandbox:
    """Check that the Landlock backend can confine *and enforces* here, or raise
    :class:`HermeticUnavailableError` (``platform`` / ``landlock-abi`` / ``preflight``).

    The preflight runs the launcher's ``--self-test``: the same confinement, then a
    TCP connect, UDP and Unix socket creation, ``listen()`` and a write outside the
    writable set must each be denied -- a kernel that accepts the syscalls without
    enforcing them is refused, not trusted.
    """
    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux"):
        raise _refusal("platform", f"Landlock is a Linux security module (this is {platform})",
                       mechanism=LANDLOCK)
    machine = _platform.machine() if machine is None else machine
    if machine not in _landlock_exec.ARCHES:
        raise _refusal("platform", f"no seccomp syscall table for {machine} "
                       f"(supported: {', '.join(sorted(_landlock_exec.ARCHES))})",
                       mechanism=LANDLOCK)
    abi = (probe_abi or _landlock_exec.probe_abi)()
    if abi < _landlock_exec.MIN_ABI:
        found = "Landlock is not enabled in this kernel" if abi <= 0 else f"Landlock ABI {abi}"
        raise _refusal(
            "landlock-abi",
            f"{found}; TCP rules need ABI >= {_landlock_exec.MIN_ABI} (Linux >= 6.7, "
            "with landlock in the lsm= list)",
            mechanism=LANDLOCK,
        )
    python = python or sys.executable
    launcher = str(Path(_landlock_exec.__file__).resolve())
    with tempfile.TemporaryDirectory(prefix="nf_landlock_probe_") as probe:
        argv = [python, "-I", "-S", launcher, "--self-test", probe]
        try:
            proc = run(argv, capture_output=True, text=True, timeout=PREFLIGHT_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            raise _refusal("preflight", f"the Landlock self-test could not run ({exc})",
                           mechanism=LANDLOCK) from exc
    failed = _self_test_failures(proc.stdout or "")
    if proc.returncode != 0 or failed is None or failed:
        detail = ((proc.stderr or "").strip() + "\n" + (proc.stdout or "").strip()).strip()
        stderr = detail[:_STDERR_CAP] or f"exit {proc.returncode}"
        what = ", ".join(failed) if failed else stderr.splitlines()[0]
        raise _refusal(
            "preflight",
            f"the Landlock self-test exited {proc.returncode} ({what})",
            stderr,
            mechanism=LANDLOCK,
        )
    return LandlockSandbox(python=python, launcher=launcher, abi=abi)


def _self_test_failures(stdout: str) -> list[str] | None:
    """The controls the self-test found NOT enforced; ``None`` if it said nothing."""
    try:
        report = json.loads(stdout.strip().splitlines()[-1])
        checks = report["checks"]
    except (IndexError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(checks, dict) or not checks:
        return None
    return [f"{name}: {state}" for name, state in checks.items() if state != "enforced"]


def select_sandbox(
    backend: str = "auto",
    *,
    bwrap: Callable[[], HermeticSandbox] | None = None,
    landlock: Callable[[], LandlockSandbox] | None = None,
) -> Sandbox:
    """The sandbox ``--hermetic-backend`` asks for: ``auto`` tries bwrap, then
    Landlock, and refuses (``check: no-backend``, every attempt listed) if neither
    works; a named backend is the only one tried. Never a silent downgrade: the
    result names the mechanism and its ``enforced`` / ``not_enforced`` controls."""
    bwrap = bwrap or preflight
    landlock = landlock or landlock_preflight
    if backend == MECHANISM:
        return bwrap()
    if backend == LANDLOCK:
        return landlock()
    if backend != "auto":
        raise ValueError(f"unknown hermetic backend {backend!r} (one of {', '.join(BACKENDS)})")
    attempts: list[HermeticUnavailableError] = []
    for attempt in (bwrap, landlock):
        try:
            return attempt()
        except HermeticUnavailableError as exc:
            attempts.append(exc)
    reasons = "; ".join(f"{a.mechanism}: {a.check}" for a in attempts)
    raise HermeticUnavailableError(
        "no-backend",
        f"--hermetic cannot isolate this replay: no sandbox backend is available here "
        f"({reasons}). Nothing was run; the replay is never run without isolation under "
        "--hermetic (ADR-0322). bwrap needs unprivileged user namespaces; Landlock needs "
        "Linux >= 6.7 with landlock enabled. Run it without --hermetic to replay "
        "un-isolated.",
        attempts=attempts,
    )
