"""Files the captured workload wrote, and their content when it ended (ADR-0321 amendment).

A mocked replay re-runs the workload. Model and tool calls are served from the
capsule, but a file the program itself appends to is appended to again: the
replay repeats the side effect (fidelity corpus S6). To let the fidelity verdict
see that, ``nova capture`` records **which files the workload's Python
process(es) opened for writing** and **the sha256 of each one after the
workload ended** in ``file-effects.json``. Replay digests the same paths after
the replayed process ends; a path whose content differs is a divergence.

Recorded: paths and digests only, never file contents. Three halves, all
fail-open towards the workload (ADR-0021) and fail-closed towards the verdict:

* **workload side** -- :func:`install_file_write_observer` (called by the
  ``sitecustomize`` loader) adds a :func:`sys.addaudithook` hook on the CPython
  audit events in :data:`OBSERVED_OPERATIONS`: opens with write intent (mode
  ``w``/``a``/``x``/``+``, or ``O_WRONLY``/``O_RDWR``/``O_CREAT``/``O_APPEND``/
  ``O_TRUNC``), renames, removals, ``os.truncate``, ``os.link``, ``os.symlink``
  and ``sqlite3.connect`` of a database file. It writes
  ``.file-effects.workload.<pid>.started`` at install and
  ``.file-effects.workload.<pid>.json`` (the paths) at interpreter exit, so a
  process that ended without its exit hand-off (``os._exit``, a signal) is
  *seen* to be incomplete rather than read as "wrote nothing".
* **orchestrator side** -- :func:`collect_file_effects` reads and removes every
  hand-off file (bounded, never following a link), drops paths NovaFabric
  itself writes, digests each remaining path and returns the record
  :func:`render_record` serialises into the capsule.
* **replay side** -- :func:`install_replay_write_observer` (called by the
  replay dispatcher) runs the same hook in the replayed process and reports its
  writes through the replay event log (:func:`replay_written_paths` reads them
  back); :func:`parse_record`, :func:`resolve_recorded_path` and
  :func:`file_state` let ``replay/_fidelity.py`` digest the recorded paths the
  replay wrote again.

**Nothing is excluded from the comparison for its name, or because it was
deleted.** An open by NovaFabric's own code is not the workload's and is not
kept (the frame check below). Every other exclusion is one of four rules, each
listed in the record with the path:

* ``moved_to_compared_file`` -- a written path that was renamed, not removed,
  to a path that is there at the end: the file itself moved, and the target is
  compared (an atomic write);
* ``stdlib_tempdir_probe`` -- the open and unlink made by CPython's
  ``tempfile._get_default_tempdir``: it takes nothing from the workload, writes
  the constant ``b"blat"`` to a random name and unlinks it before returning;
* ``import_bytecode_cache`` -- the import system's ``_write_atomic`` called
  through ``_cache_bytecode``: content derived by the interpreter from a source
  file. ``py_compile`` output and a ``.pyc`` the workload writes are not this;
* ``kernel_or_device_interface`` -- ``/proc``, ``/sys`` and ``/dev`` other than
  ``/dev/shm``: interfaces, not files that persist.

A written path that is gone at the end is otherwise ``{state: absent, via:
discarded}``: what it held cannot be compared. A removal or rename of a file the
run had not written is ``{state: absent, via: removed|renamed}``.

Known limits (documented, not hidden): only Python processes that load the
loader are observed (also Python children whose environment dropped NovaFabric's
variables -- at capture under the local runner, through the same hand-off files,
and at replay: ``replay/_child_observer.py`` duplicates this observer, stdlib
only, and a test pins its constants to these). Not seen at all: a non-Python
child process (``bash -c 'echo > f'``), writes by C code that raises no audit
event (SQLite's own journals and ``ATTACH``, HDF5, DuckDB, ``ctypes``),
directory creation and removal, and a ``fork()`` child that never execs (it
inherits the hook but not the hand-off). An ``os.open(..., dir_fd=...)`` is
resolved against the working directory. Digests are only computed for the local
runner: under a container or batch runner the paths name another filesystem, so
no record is written (the replay's ``file_effects`` is then not compared).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import sysconfig
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Final

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleSpecialFileError,
    capsule_root_pin_scope,
    current_capsule_dir,
    open_capsule_file_for_write,
    pin_capsule_root,
    read_capsule_file,
)
from novafabric._decode_error import without_document
from novafabric.capture._locks import CaptureLock

__all__ = [
    "FILE_EFFECTS_REF",
    "FILE_EFFECTS_SCHEMA",
    "FileEffectsRecord",
    "FileState",
    "InvalidFileEffectsError",
    "collect_file_effects",
    "display_path",
    "file_state",
    "install_file_write_observer",
    "not_observed_record",
    "install_replay_write_observer",
    "parse_record",
    "replay_truncated_paths",
    "replay_written_paths",
    "render_record",
    "resolve_recorded_path",
    "scope_rule",
]

#: Capsule-relative path of the record.
FILE_EFFECTS_REF: Final[str] = "file-effects.json"
#: Record format identifier (bumped on an incompatible change).
FILE_EFFECTS_SCHEMA: Final[str] = "novafabric.file-effects/1"
#: What observed the writes.
OBSERVER: Final[str] = "python-open-audit-hook"
#: The operations a record was made from (``operations`` in the record). A record
#: made from fewer (an earlier release) cannot be compared.
OBSERVED_OPERATIONS: Final[tuple[str, ...]] = (
    "open", "rename", "remove", "truncate", "link", "symlink", "sqlite3.connect", "spawn",
)
#: Audit events the observer reads.
_OBSERVED_EVENTS: Final[frozenset[str]] = frozenset({
    "open", "os.rename", "os.remove", "os.truncate", "os.link", "os.symlink",
    "sqlite3.connect", "subprocess.Popen", "os.posix_spawn", "os.system",
})
_STARTS_A_PROGRAM: Final[frozenset[str]] = frozenset(
    {"subprocess.Popen", "os.posix_spawn", "os.system"}
)
#: Why a path is excluded from the comparison (``excluded[].rule``). Each rule and
#: its justification is in the module docstring; there is no rule for a name, or
#: for a deletion.
RULE_MOVED: Final[str] = "moved_to_compared_file"
RULE_PROBE: Final[str] = "stdlib_tempdir_probe"
RULE_BYTECODE: Final[str] = "import_bytecode_cache"
RULE_DEVICE: Final[str] = "kernel_or_device_interface"
_EXCLUSION_RULES: Final[frozenset[str]] = frozenset(
    {RULE_MOVED, RULE_PROBE, RULE_BYTECODE, RULE_DEVICE}
)
#: ``via`` of an absent entry: the run removed, or renamed away, a file it had not
#: written; or it wrote the file and then discarded it.
VIA_REMOVED: Final[str] = "removed"
VIA_RENAMED: Final[str] = "renamed"
VIA_DISCARDED: Final[str] = "discarded"
_VIA: Final[frozenset[str]] = frozenset({VIA_REMOVED, VIA_RENAMED, VIA_DISCARDED})
#: Stands for a file opened with no name (``O_TMPFILE``) in its directory.
UNNAMED_FILE: Final[str] = "(unnamed temporary file)"

HANDOFF_PREFIX: Final[str] = ".file-effects.workload."
_STARTED_SUFFIX: Final[str] = ".started"
_DONE_SUFFIX: Final[str] = ".json"

#: Distinct written paths one process keeps; beyond it the record is incomplete.
MAX_PATHS_PER_PROCESS: Final[int] = 1024
#: Distinct written paths one capsule records; beyond it the record is incomplete.
MAX_PATHS: Final[int] = 4096
#: Longest path kept (characters); a longer one makes the record incomplete.
MAX_PATH_CHARS: Final[int] = 4096
#: Hand-off files read per capsule, and bytes per hand-off file.
MAX_HANDOFF_FILES: Final[int] = 1024
MAX_HANDOFF_BYTES: Final[int] = 8 * 1024 * 1024
#: Largest file digested; a larger one is recorded by size and is not comparable.
MAX_DIGEST_BYTES: Final[int] = 1024 * 1024 * 1024

#: File states. ``file`` carries a digest; ``too_large`` / ``unreadable`` cannot
#: be compared; ``absent`` and ``not_regular`` compare by state alone.
STATE_FILE: Final[str] = "file"
STATE_ABSENT: Final[str] = "absent"
STATE_NOT_REGULAR: Final[str] = "not_regular"
STATE_TOO_LARGE: Final[str] = "too_large"
STATE_UNREADABLE: Final[str] = "unreadable"
_STATES: Final[frozenset[str]] = frozenset(
    {STATE_FILE, STATE_ABSENT, STATE_NOT_REGULAR, STATE_TOO_LARGE, STATE_UNREADABLE}
)
UNCOMPARABLE_STATES: Final[frozenset[str]] = frozenset({STATE_TOO_LARGE, STATE_UNREADABLE})

_WRITE_MODE_CHARS: Final[frozenset[str]] = frozenset("wax+")
_WRITE_FLAGS: Final[int] = (
    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
)
#: Pseudo filesystems: an open there is a device or kernel interface, not a file effect.
_PSEUDO_ROOTS: Final[tuple[str, ...]] = ("/dev", "/proc", "/sys")
#: NovaFabric's own package directory: an open called from code in it is the
#: capture writing its capsule (often ``os.open(name, dir_fd=...)``, whose audit
#: event carries the bare name only), never a workload effect.
_PACKAGE_DIR: Final[str] = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep
#: Frames looked through for the code that asked for the open (stdlib frames --
#: ``pathlib``, ``io`` wrappers -- are skipped; the first other frame decides).
_MAX_CALLER_FRAMES: Final[int] = 8


class InvalidFileEffectsError(ValueError):
    """A ``file-effects.json`` or a hand-off file is not well formed."""


# ── workload side ────────────────────────────────────────────────────────────


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def scope_rule(path: str) -> str | None:
    """The rule that excludes *path* by where it is: a kernel or device interface."""
    if _under(path, "/dev/shm"):
        return None  # a memory file system: its files are files
    return RULE_DEVICE if any(_under(path, r) for r in _PSEUDO_ROOTS) else None


def _settled(raw: str, *, follow: bool) -> str:
    """The absolute path of *raw*. A name under a kernel interface that leads out of
    it (``/proc/self/cwd/...``) is the file it leads to, as this process sees it;
    *follow* False leaves the last component alone (a rename or removal)."""
    text = os.path.abspath(raw)
    if scope_rule(text) is None:
        return text
    real = os.path.realpath(raw) if follow else os.path.join(
        os.path.realpath(os.path.dirname(raw) or "."), os.path.basename(raw)
    )
    return text if scope_rule(real) else real


_PYTHON_NAME = re.compile(r"(?:python|pypy)(?:\d+(?:\.\d+)*)?[dt]?(?:\.exe)?", re.IGNORECASE)
#: Flags under which an interpreter does not load the observers' ``sitecustomize``.
_SKIPS_SITE = frozenset("IES")


def _skips_site(options: list[str]) -> bool:
    """Do the interpreter's own options include ``-I``, ``-E`` or ``-S``?"""
    words = iter(options)
    for word in words:
        if word == "--check-hash-based-pycs":
            next(words, None)
        elif word.startswith("--") and len(word) > 2:
            continue
        elif not word.startswith("-") or word in ("-", "--"):
            return False  # the script: what follows is the program's own
        else:
            for index, letter in enumerate(word[1:], start=1):
                if letter in "cm":
                    return False
                if letter in _SKIPS_SITE:
                    return True
                if letter in "WX":
                    if index == len(word) - 1:
                        next(words, None)
                    break
    return False


def _loader_dir() -> str | None:
    """The directory of the ``sitecustomize`` that installed the observers."""
    where = getattr(sys.modules.get("sitecustomize"), "__file__", None)
    return os.path.dirname(os.path.realpath(where)) if where else None


def _reaches_loader(env: Any, site: str | None) -> bool:
    """Does a child started with *env* find the observers' loader on ``PYTHONPATH``?"""
    if not site:
        return False
    try:
        mapping: Any = os.environ if env is None else env
        value = mapping["PYTHONPATH"] if "PYTHONPATH" in mapping else mapping.get(b"PYTHONPATH", "")
        entries = os.fsdecode(value).split(os.pathsep)
        return any(e and os.path.realpath(e) == site for e in entries)
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def observed_program(
    program: Any, argv: Any, cwd: Any, env: Any, site: str | None = None
) -> bool:
    """Is the program a spawn starts a Python that loads the observers? Anything
    that cannot be shown to be one (a shell, a compiled program, ``python -I``) is not."""
    try:
        if not _reaches_loader(env, site):
            return False
        name = os.fsdecode(program)
        if os.sep not in name:
            search = (env or os.environ).get("PATH", os.defpath)
            name = shutil.which(name, path=os.fsdecode(search)) or ""
        elif cwd:
            name = os.path.join(os.fsdecode(cwd), name)
        if not name:
            return False
        with open(name, "rb") as handle:
            header = handle.read(512)
        options = [os.fsdecode(a) for a in list(argv)[1:]]
        if header.startswith(b"#!"):
            words = header[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
            if words and os.path.basename(words[0]) == "env":
                words = words[1:]
                while words and (words[0].startswith("-") or "=" in words[0]):
                    # env's own -S only splits the line; any other option or a
                    # PYTHON* assignment may change the child's environment
                    if words[0] not in ("-S", "--split-string") or words[0].startswith("PYTHON"):
                        return False
                    words = words[1:]
            if not words:
                return False
            if words[0] == "/bin/sh":  # the trampoline pip and uv write for a long path
                lines = header.split(b"\n")
                return len(lines) > 1 and lines[1].startswith(b"'''exec' ")
            return bool(_PYTHON_NAME.fullmatch(os.path.basename(words[0]))) and not (
                _skips_site(words[1:] + ["-"])
            )
        real = os.path.basename(os.path.realpath(name))
        return bool(_PYTHON_NAME.fullmatch(real)) and not _skips_site(options)
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


#: Directories the probe rule trusts: the system's own, found by their real path.
_SYSTEM_DIRS = frozenset({"/usr/bin", "/bin", "/usr/sbin", "/sbin"})
#: ``uname`` with only these flags, and no operand, prints and writes nothing.
_UNAME_FLAGS = re.compile(r"-[amnoprsvi]+")
#: Variables that make the dynamic loader or the C library load code or write a
#: diagnostic file from inside the probe (``LD_PRELOAD``, ``LD_DEBUG_OUTPUT``,
#: ``DYLD_INSERT_LIBRARIES``, macOS ``MallocStackLogging``, ``GCONV_PATH`` modules).
#: ``NLSPATH``, ``LOCPATH`` and ``TZDIR`` only name data files and are not listed.
_LOADER_ENV_PREFIXES = ("LD_", "DYLD_", "MALLOC", "Malloc", "GLIBC_", "GCONV_")
#: Magic numbers of a native executable (ELF, Mach-O): a script is another program.
_NATIVE_MAGIC = (
    b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
)


def _process_environment_names() -> list[str]:
    """The names in the C environment of this process, which a child started without an
    ``env`` inherits. ``os.environ`` is a copy taken at start: ``os.putenv`` and C code
    change the environment and not the copy. Raises where libc does not expose it."""
    import ctypes

    environ = ctypes.POINTER(ctypes.c_char_p).in_dll(ctypes.CDLL(None), "environ")
    names: list[str] = []
    while len(names) < 65536:
        entry = environ[len(names)]
        if entry is None:
            return names
        names.append(os.fsdecode(entry.split(b"=", 1)[0]))
    raise OverflowError("environment too large to read")


def _loads_or_logs(env: Any) -> bool:
    """Does the child's environment hold a variable of the loader or the C library
    that can make it load code or write a file? Without an ``env`` the child inherits
    this process's real environment; when that cannot be read the answer is yes."""
    try:
        names = (
            _process_environment_names() if env is None
            else [os.fsdecode(key) for key, _ in env.items()]  # as subprocess reads it
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return True
    return any(name.startswith(_LOADER_ENV_PREFIXES) for name in names)


def popen_without_preexec(frame: Any) -> bool:
    """Did the ``subprocess.Popen`` that raised the audit event run no ``preexec_fn``?
    That function is Python code the forked child runs before it executes the program;
    the event does not carry it, so it is read from ``Popen._execute_child``'s locals.
    Anything else the event came from is not shown to be a plain Popen."""
    try:
        return bool(
            frame is not None
            and frame.f_code.co_name == "_execute_child"
            and os.path.basename(frame.f_code.co_filename) == "subprocess.py"
            and frame.f_locals.get("preexec_fn", True) is None
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def _system_program(program: Any, cwd: Any, env: Any) -> str | None:
    """The system program ``exec`` runs for *program*, else ``None``.

    A name with a directory is run as given: only an absolute one qualifies. A bare name
    is looked up on the child's ``PATH`` as ``subprocess`` does, entry by entry, and a
    relative entry is relative to the child's working directory. The first executable
    found decides: it must live in a system directory (by real path) and be native."""
    name = os.fsdecode(program)
    here = os.path.join(os.getcwd(), os.fsdecode(cwd)) if cwd else os.getcwd()
    if os.sep in name:
        found = [name] if os.path.isabs(name) else []
    else:
        found = [os.path.join(here, os.fsdecode(d), name) for d in os.get_exec_path(env)]
    for path in found:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            if os.path.realpath(os.path.dirname(path)) not in _SYSTEM_DIRS:
                return None
            with open(path, "rb") as handle:
                return path if handle.read(4).startswith(_NATIVE_MAGIC) else None
    return None


def read_only_probe(program: Any, argv: Any, cwd: Any, env: Any) -> bool:
    """Is the program a ``subprocess.Popen`` starts one of the system's own probes?

    Only ``uname``, with listed flags and no operand, found in a system directory
    (never a same-named program elsewhere on ``PATH``), as a native executable, under
    the name it is called by, and with no loader variable in the child's environment.
    ``os.posix_spawn`` is never asked: its file actions can open a file in the C library
    without an audit event, and its event does not say whether the name is searched for.
    A shell, any other program and any other flag are not probes: unknown is not observed.
    Whatever the probe prints goes where the parent sent it; a file the parent opens for
    that with ``open`` or ``os.open`` is itself observed."""
    try:
        if _loads_or_logs(env):
            return False
        path = _system_program(program, cwd, env)
        words = [os.fsdecode(a) for a in list(argv)]
        if path is None or not words or os.path.basename(words[0]) != os.path.basename(path):
            return False
        return os.path.basename(path) == "uname" and all(
            _UNAME_FLAGS.fullmatch(option) for option in words[1:]
        )
    except Exception as exc:  # noqa: BLE001 -- unknown is not observed
        if _raised_by_a_signal_handler(exc):
            raise
        return False


def _unnamed(flags: Any) -> bool:
    """``O_TMPFILE``: the path is the directory, the file opened has no name."""
    anonymous = getattr(os, "O_TMPFILE", 0)
    return bool(anonymous) and isinstance(flags, int) and flags & anonymous == anonymous


def code_rule(frame: Any, stdlib: tuple[str, ...]) -> str | None:
    """The exclusion rule tied to the code that asked for the file operation."""
    if frame is None:
        return None
    name, where = frame.f_code.co_name, frame.f_code.co_filename
    if (
        name == "_get_default_tempdir" and where.startswith(stdlib)
        and os.path.basename(where) == "tempfile.py"
    ):
        return RULE_PROBE
    frozen = "<frozen importlib._bootstrap_external>"
    if name != "_write_atomic" or where != frozen:
        return None
    # get_code computes the cache path from the source; a direct call does not.
    for caller in ("set_data", "_cache_bytecode", "get_code"):
        frame = frame.f_back
        if frame is None or (frame.f_code.co_name, frame.f_code.co_filename) != (caller, frozen):
            return None
    return RULE_BYTECODE


def write_intent(mode: Any, flags: Any) -> bool:
    """Does an ``open`` audit event's ``(mode, flags)`` open a file for writing?"""
    if isinstance(mode, str) and _WRITE_MODE_CHARS.intersection(mode):
        return True
    return isinstance(flags, int) and not isinstance(flags, bool) and bool(flags & _WRITE_FLAGS)


def _stdlib_prefixes() -> tuple[str, ...]:
    paths = sysconfig.get_paths()
    return tuple(
        os.path.abspath(paths[k]).rstrip(os.sep) + os.sep
        for k in ("stdlib", "platstdlib") if paths.get(k)
    )


def _called_from_novafabric(frame: Any, stdlib: tuple[str, ...]) -> bool:
    """Is the first non-stdlib frame from *frame* outward NovaFabric's own code?"""
    for _ in range(_MAX_CALLER_FRAMES):
        if frame is None:
            return False
        name = frame.f_code.co_filename
        if name.startswith(_PACKAGE_DIR):
            return True
        if not (name.startswith(stdlib) or name.startswith("<")):
            return False  # the workload's own code (a tool body included)
        frame = frame.f_back
    return False


def _raised_by_a_signal_handler(exc: BaseException) -> bool:
    """Did *exc* come out of a signal handler that ran while the observer did?

    Python calls a handler with the frame it interrupted. In the traceback that is the
    frame before the handler's own, and nothing the observer calls is given that one.
    """
    at = exc.__traceback__
    while at is not None and at.tb_next is not None:
        for value in at.tb_next.tb_frame.f_locals.values():
            given = value if isinstance(value, tuple) else (value,)  # ``def handler(*args)``
            if any(one is at.tb_frame for one in given):
                return True
        at = at.tb_next
    return False


def _stat(path: str, *, follow: bool) -> os.stat_result | None:
    """``None`` when nothing is there. ``os.path.isdir`` and ``lexists`` would also take
    a signal handler's ``TimeoutError`` for that."""
    try:
        return os.stat(path, follow_symlinks=follow)
    except (OSError, ValueError) as exc:
        if _raised_by_a_signal_handler(exc):
            raise
        return None


class FileWriteObserver:
    """Keep the absolute path of every file this process opens for writing.

    *skip_roots*: directories NovaFabric writes in (the capsule at capture, the
    replay event log at replay); opens under them are never kept.
    """

    def __init__(self, skip_roots: list[Path], *, cap: int = MAX_PATHS_PER_PROCESS) -> None:
        self._skip = tuple(os.path.abspath(r) for r in skip_roots)
        self._stdlib = _stdlib_prefixes()
        self._site = _loader_dir()
        self._own_code = _PACKAGE_DIR
        self._cap = cap
        self._paths: set[str] = set()
        #: Absolute paths already handled (kept or skipped): a repeated write to the
        #: same file -- and the second audit event of one ``open`` -- costs one lookup.
        self._renames: set[tuple[str, str, bool]] = set()
        self._removed: set[str] = set()
        self._remove_attempted: set[str] = set()
        #: Paths excluded by a rule tied to the code that touched them.
        self._ruled: dict[str, str] = {}
        self._databases: set[str] = set()
        #: ``time.monotonic_ns`` of each path's last write or rename into it, and of
        #: each rename away (path -> (when, is a directory)): which came last,
        #: across processes, says whether the path holds what was written.
        self._writes: dict[str, int] = {}
        self._left: dict[str, tuple[int, bool]] = {}
        #: Paths opened with truncation (they cannot have been left as found).
        self._truncated: set[str] = set()
        #: A program was started that does not report its file writes.
        self.unobserved_child = False
        #: This process forked: what the child writes is not observed.
        self.forked = False
        self.capped = False
        self._pid = os.getpid()
        self._active = False
        self._lock = CaptureLock()
        self._busy = threading.local()

    @property
    def paths(self) -> list[str]:
        with self._lock:
            return sorted(self._paths)

    @property
    def renamed(self) -> list[list[Any]]:
        """``[source, target, is a directory]`` per rename."""
        with self._lock:
            return [list(m) for m in sorted(self._renames)]

    @property
    def removed(self) -> list[str]:
        with self._lock:
            return sorted(self._removed)

    @property
    def remove_attempted(self) -> list[str]:
        """Removals of a path that held nothing."""
        with self._lock:
            return sorted(self._remove_attempted)

    @property
    def ruled(self) -> list[list[str]]:
        """``[path, rule]`` per path a code-tied rule excludes."""
        with self._lock:
            return [list(m) for m in sorted(self._ruled.items())]

    @property
    def databases(self) -> list[str]:
        """Database files connected to with write access."""
        with self._lock:
            return sorted(self._databases)

    @property
    def writes(self) -> list[list[Any]]:
        with self._lock:
            return [[p, t] for p, t in sorted(self._writes.items())]

    @property
    def left(self) -> list[list[Any]]:
        with self._lock:
            return [[p, t, d] for p, (t, d) in sorted(self._left.items())]

    @property
    def truncated(self) -> list[str]:
        with self._lock:
            return sorted(self._truncated)

    def _fork(self) -> None:
        if self._active and os.getpid() == self._pid:
            self.forked = True

    def install(self) -> bool:
        try:
            sys.addaudithook(self._hook)
            # Runs before os.fork, forkpty and a subprocess preexec_fn.
            if hasattr(os, "register_at_fork"):
                os.register_at_fork(before=self._fork)
        except Exception:  # noqa: BLE001 -- observation must never break the workload
            return False
        self._pid = os.getpid()
        self._active = True
        return True

    def stop(self) -> None:
        """Stop observing (an audit hook cannot be removed)."""
        self._active = False

    def _hook(self, event: str, args: tuple[Any, ...]) -> None:
        # Cheapest tests first: this runs for every audit event of the process.
        if (
            event not in _OBSERVED_EVENTS or not self._active
            or getattr(self._busy, "on", False)
        ):
            return
        self._busy.on = True
        try:
            if event == "open":
                if len(args) < 3 or not (_unnamed(args[2]) or write_intent(args[1], args[2])):
                    return
            if event in _STARTS_A_PROGRAM:
                self._started(event, args, sys._getframe(1))
                return
            frame = sys._getframe(1)
            if os.getpid() != self._pid or _called_from_novafabric(frame, self._stdlib):
                return
            rule = code_rule(frame, self._stdlib)
            if event == "open":
                if rule is None:
                    self._opened(args)
                elif rule == RULE_PROBE:  # the bytecode cache is listed at its rename
                    self._exclude(os.path.abspath(os.fsdecode(args[0])), rule)
            elif rule is not None:
                if rule == RULE_BYTECODE and event == "os.rename":
                    self._exclude(os.path.abspath(os.fsdecode(args[1])), rule)
            elif event == "os.rename":
                self._renaming(args)
            elif event == "os.remove":
                self._removing(args)
            elif event == "os.truncate":
                self._written(args[0], None)
            elif event == "os.link":
                self._written(args[1], args[3])
            elif event == "os.symlink":
                self._written(args[1], args[2])
            elif event == "sqlite3.connect":
                self._connected(args[0])
        except Exception as exc:  # noqa: BLE001 -- observation must never break the workload
            # A time limit of the workload's own: it stops the operation, as without capture.
            if _raised_by_a_signal_handler(exc):
                raise
        finally:
            self._busy.on = False

    def _started(self, event: str, args: tuple[Any, ...], frame: Any) -> None:
        """A program is started: when it cannot be shown to report its file writes
        (a shell, a compiled program, ``python -I``), the record is incomplete."""
        if os.getpid() != self._pid:
            return
        origin = frame
        while frame is not None:  # the standard library and our own wrapper are not the caller
            name = frame.f_code.co_filename
            wrapper = frame.f_code.co_name == "__init__" and name.endswith("child_observer.py")
            if not (wrapper or name.startswith(self._stdlib) or name.startswith("<")):
                break
            frame = frame.f_back
        if frame is not None and frame.f_code.co_filename.startswith(self._own_code):
            return  # NovaFabric's own
        if event == "os.system":
            observed = False
        elif event == "subprocess.Popen":
            observed = observed_program(args[0], args[1], args[2], args[3], self._site) or (
                read_only_probe(args[0], args[1], args[2], args[3])
                and popen_without_preexec(origin)
            )
        else:
            observed = observed_program(args[0], args[1], None, args[2], self._site)
        if not observed:
            self.unobserved_child = True

    def _exclude(self, path: str, rule: str) -> None:
        with self._lock:
            if len(self._ruled) >= self._cap or len(path) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._ruled[path] = rule

    def _keep(self, path: str, *, database: bool = False) -> None:
        with self._lock:
            if database:
                self._databases.add(path)
            if path in self._writes or len(self._writes) < self._cap:
                self._writes[path] = time.monotonic_ns()
            if path in self._paths:
                return
            if len(self._paths) >= self._cap or len(path) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._paths.add(path)

    def _written(self, raw: Any, dir_fd: Any) -> None:
        """A change made without an ``open``: truncate, hard link, symbolic link."""
        if isinstance(raw, int):
            raw = os.readlink(f"/proc/self/fd/{raw}")
        path = self._target(raw, dir_fd)
        if path is not None and not any(_under(path, r) for r in self._skip):
            self._keep(path)

    def _connected(self, database: Any) -> None:
        """A SQLite connection that can write; SQLite's own writes raise no event."""
        text = os.fsdecode(database)
        if text.startswith("file:"):
            parts = urllib.parse.urlsplit(text)
            query = urllib.parse.parse_qs(parts.query)
            if query.get("mode") in (["memory"], ["ro"]) or query.get("immutable") == ["1"]:
                return
            text = urllib.parse.unquote(parts.path)
        if text in ("", ":memory:"):
            return
        path = _settled(text, follow=True)
        if not any(_under(path, r) for r in self._skip):
            self._keep(path, database=True)

    def _target(self, raw: Any, dir_fd: Any) -> str | None:
        """The absolute path of a rename or removal argument; ``None`` (and the
        report incomplete) when its directory descriptor cannot be resolved."""
        text = os.fsdecode(raw)
        if not os.path.isabs(text) and isinstance(dir_fd, int) and dir_fd >= 0:
            try:
                text = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), text)
            except OSError as exc:
                if _raised_by_a_signal_handler(exc):
                    raise
                self.capped = True
                return None
        return _settled(text, follow=False)

    def _ignored(self, path: str) -> bool:
        return scope_rule(path) is not None or any(_under(path, r) for r in self._skip)

    def _renaming(self, args: tuple[Any, ...]) -> None:
        source, target = self._target(args[0], args[2]), self._target(args[1], args[3])
        if source is None or target is None or source == target:
            return
        moved = _stat(source, follow=False)
        if moved is None or (self._ignored(source) and self._ignored(target)):
            return  # the hook runs before the call: nothing is there to move
        folder = _stat(os.path.dirname(target), follow=True)
        if folder is None or folder.st_dev != moved.st_dev:
            return  # no such target directory, or the call fails (EXDEV): nothing moves
        move = (source, target, stat.S_ISDIR(moved.st_mode))
        with self._lock:
            if len(self._renames) >= self._cap or max(len(source), len(target)) > MAX_PATH_CHARS:
                self.capped = True
                return
            self._renames.add(move)
            self._moved_away(*move)

    def _moved_away(self, source: str, target: str, is_dir: bool) -> None:
        """*source* no longer holds what was written there; a later write makes
        it hold again, and then this rename does not explain its absence. Called
        with the lock held."""
        def inside(path: str) -> bool:
            return path == source or (is_dir and path.startswith(source + "/"))

        now = time.monotonic_ns()
        self._left[source] = (now, is_dir)
        if is_dir:
            for p in [p for p in self._writes if inside(p)]:
                self._writes[target + p[len(source):]] = now
        else:
            self._writes[target] = now

    def _removing(self, args: tuple[Any, ...]) -> None:
        path = self._target(args[0], args[1])
        if path is None or self._ignored(path) or len(path) > MAX_PATH_CHARS:
            return
        there = _stat(path, follow=False) is not None
        with self._lock:
            kept = self._removed if there else self._remove_attempted
            if len(kept) >= self._cap:
                self.capped = self.capped or there
                return
            kept.add(path)

    def _opened(self, args: tuple[Any, ...]) -> None:
        path, flags = args[0], args[2]
        if isinstance(path, int):
            return
        decoded = os.fsdecode(path)
        text = _settled(decoded, follow=True)
        if _unnamed(flags):
            # No name, so nothing to compare: written and discarded.
            unnamed = os.path.join(text, UNNAMED_FILE)
            self._keep(unnamed)
            with self._lock:
                self._removed.add(unnamed)
            return
        there = _stat(text, follow=True)
        if there is not None and stat.S_ISDIR(there.st_mode):
            return  # no directory opens as a file: tempfile.TemporaryFile's opener
        if (
            isinstance(flags, int) and flags & os.O_TRUNC and not flags & os.O_EXCL
            and (os.access(text, os.W_OK) or _stat(text, follow=False) is None)
        ):
            with self._lock:  # empties what is there, or makes it: not left as found
                self._truncated.add(text)
        if not any(_under(text, r) for r in self._skip):
            self._keep(text)


def _write_handoff(capsule_dir: Path, name: str, payload: bytes) -> bool:
    try:
        with open_capsule_file_for_write(
            capsule_dir, name, mode="x", operation="the file-effects hand-off"
        ) as handle:
            handle.write(payload)
        return True
    except Exception:  # noqa: BLE001 -- fail-open in the workload
        return False


def _flush_at_exit(
    observer: FileWriteObserver, capsule_dir: Path, pid: int, identity: tuple[int, int]
) -> None:
    if os.getpid() != pid:
        return  # a fork() child inherited the handler; its parent hands off
    observer.stop()
    payload = json.dumps({
        "pid": pid, "paths": observer.paths, "capped": observer.capped,
        "renamed": observer.renamed, "removed": observer.removed,
        "ruled": observer.ruled, "databases": observer.databases,
        "writes": observer.writes, "left": observer.left, "forked": observer.forked,
        "unobserved_child": observer.unobserved_child,
    }).encode("utf-8")
    try:
        # The capsule directory may have been replaced (by a link) since install:
        # write into the directory capture created, or nowhere.
        with capsule_root_pin_scope():
            capsule_dir = current_capsule_dir(capsule_dir)  # the workload may have renamed it
            pin_capsule_root(capsule_dir, identity)
            _write_handoff(capsule_dir, f"{HANDOFF_PREFIX}{pid}{_DONE_SUFFIX}", payload + b"\n")
    except Exception:  # noqa: BLE001 -- fail-open in the workload
        pass


def install_file_write_observer(capsule_dir: Path) -> FileWriteObserver | None:
    """Observe this process's file writes; hand them to the orchestrator at exit.

    Returns the observer, or ``None`` when it could not be installed. A process
    that is not observed writes no ``.started`` marker; when no process at all
    was observed the capsule gets no record, and replay reports its file
    effects as not compared (never as equal).
    """
    capsule_dir = Path(capsule_dir)
    pid = os.getpid()
    try:
        st = os.lstat(capsule_dir)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None  # a link or something else: write nothing through it
    identity = (st.st_dev, st.st_ino)
    if not _write_handoff(capsule_dir, f"{HANDOFF_PREFIX}{pid}{_STARTED_SUFFIX}", b""):
        return None
    observer = FileWriteObserver([])  # a workload write in the capsule dir is a write too
    if not observer.install():
        return None
    # Registered from sitecustomize, before the workload's own handlers: atexit
    # runs last-registered first, so this one runs after them and sees their writes.
    atexit.register(_flush_at_exit, observer, capsule_dir, pid, identity)
    return observer


def _report_at_exit(
    observer: FileWriteObserver, emit: Callable[..., None], pid: int
) -> None:
    if os.getpid() != pid:
        return
    observer.stop()
    emit(
        REPLAY_WRITES_EVENT, paths=observer.paths, capped=observer.capped,
        renamed=observer.renamed, removed=observer.removed,
        remove_attempted=observer.remove_attempted, forked=observer.forked,
        truncated=observer.truncated, unobserved_child=observer.unobserved_child,
    )


#: Replay event-log events (``replay/_contract.py:ReplayEventLog``).
REPLAY_OBSERVER_EVENT: Final[str] = "file_observer_installed"
REPLAY_WRITES_EVENT: Final[str] = "files_written"


def install_replay_write_observer(
    emit: Callable[..., None], *, skip_roots: list[Path]
) -> FileWriteObserver | None:
    """The same observer in a replayed process: it reports through *emit*
    (``file_observer_installed`` now, ``files_written`` at interpreter exit), so
    replay can tell the recorded files the replay wrote again from those it
    never touched."""
    observer = FileWriteObserver(skip_roots)
    if not observer.install():
        return None
    emit(REPLAY_OBSERVER_EVENT)
    atexit.register(_report_at_exit, observer, emit, os.getpid())
    return observer


def follow_renames(
    written: set[str], moves: Iterable[tuple[str, str, bool]]
) -> tuple[set[str], dict[str, str]]:
    """Every path holding what a run produced once its renames are followed (a
    rename target, and what a renamed directory carried), and where each such
    path that was moved went."""
    produced, gone_to = set(written), {}
    ordered = sorted(moves)
    for _ in range(len(ordered) + 1):  # chains, in whatever order they were reported
        changed = False
        for source, target, is_dir in ordered:
            pairs = [(source, target)] if not is_dir else [
                (p, target + p[len(source):]) for p in produced if p.startswith(source + "/")
            ]
            for old, new in pairs:
                if old in produced:
                    gone_to[old] = new
                if new not in produced:
                    produced.add(new)
                    changed = True
        if not changed:
            break
    for source, target, is_dir in ordered:
        if is_dir and not any(p.startswith(source + "/") for p in produced):
            produced.add(target)  # a directory moved with files nothing observed
    return produced, gone_to


def _moves(listed: Any) -> list[tuple[str, str, bool]]:
    """``[source, target, is_dir]`` triples; malformed ones are dropped."""
    return [
        (m[0], m[1], bool(m[2])) for m in listed or []
        if isinstance(m, list) and len(m) == 3 and all(isinstance(p, str) for p in m[:2])
    ]


def replay_removed_paths(events: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """``(every path the replay tried to remove or renamed away, those of them
    that held something)``, from the replay event log."""
    attempted: set[str] = set()
    removed: set[str] = set()
    for ev in events:
        if ev.get("event") != REPLAY_WRITES_EVENT:
            continue
        sources = [m[0] for m in _moves(ev.get("renamed"))]
        removed.update(p for p in [*(ev.get("removed") or []), *sources] if isinstance(p, str))
        attempted.update(p for p in ev.get("remove_attempted") or [] if isinstance(p, str))
    return attempted | removed, removed


def replay_truncated_paths(events: list[dict[str, Any]]) -> set[str]:
    """The paths the replayed processes opened for truncation (emptied or made)."""
    out: set[str] = set()
    for ev in events:
        if ev.get("event") == REPLAY_WRITES_EVENT:
            out.update(p for p in ev.get("truncated") or [] if isinstance(p, str))
    return out


def replay_written_paths(events: list[dict[str, Any]]) -> tuple[set[str] | None, str | None]:
    """The absolute paths the replayed processes wrote or renamed into place, from
    the replay event log, or ``(None, why they are not known)``: no observer, a
    process that ended without reporting (``os._exit``), a started program that may
    not report its writes, or a cap hit."""
    installed: set[Any] = set()
    reported: set[Any] = set()
    paths: set[str] = set()
    moves: list[tuple[str, str, bool]] = []
    for ev in events:
        kind = ev.get("event")
        if kind == REPLAY_OBSERVER_EVENT:
            installed.add(ev.get("pid"))
        elif kind == REPLAY_WRITES_EVENT:
            listed = ev.get("paths")
            if ev.get("capped") is not False or not isinstance(listed, list):
                return None, "a replayed process wrote more files than the observer keeps"
            if ev.get("forked"):
                return None, (
                    "a replayed process forked; what its forked child wrote is not observed"
                )
            if ev.get("unobserved_child"):
                return None, (
                    "a replayed process started a program that is not shown to report its "
                    "file writes"
                )
            reported.add(ev.get("pid"))
            paths.update(p for p in listed if isinstance(p, str))
            moves += _moves(ev.get("renamed"))
    if not installed:
        return None, "the replayed process's file writes were not observed"
    if installed - reported:
        return None, (
            "a replayed process ended without reporting its file writes (os._exit or a signal)"
        )
    return follow_renames(paths, moves)[0], None


# ── file state (both sides) ──────────────────────────────────────────────────


@dataclass(frozen=True)
class FileState:
    """One path's state at the end of a run."""

    path: str  # display form: see :func:`display_path`
    state: str
    sha256: str | None = None
    size_bytes: int | None = None
    #: Why the file is absent: removed, renamed or discarded (module docstring).
    via: str | None = None
    #: A SQLite database file: compared by content, never outcome evidence.
    database: bool = False

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"path": self.path, "state": self.state}
        if self.sha256 is not None:
            out["sha256"] = self.sha256
        if self.size_bytes is not None:
            out["size_bytes"] = self.size_bytes
        if self.via is not None:
            out["via"] = self.via
        if self.database:
            out["database"] = True
        return out

    def describe(self) -> str:
        """Short form for a fidelity difference: a digest or a state name."""
        if self.state == STATE_FILE and self.sha256:
            return self.sha256
        if self.state == STATE_TOO_LARGE and self.size_bytes is not None:
            return f"too_large({self.size_bytes} bytes)"
        return self.state


def _pending_journal(path: Path, opener: Callable[[Path], int] | None) -> bool:
    for suffix in ("-wal", "-journal"):
        try:
            if opener is None:
                size = os.stat(f"{path}{suffix}").st_size
            else:
                fd = opener(Path(f"{path}{suffix}"))
                try:
                    size = os.fstat(fd).st_size
                finally:
                    os.close(fd)
        except CapsuleEntryError:
            return True  # something is there that is not read: unknown is pending
        except OSError:
            continue
        if size:
            return True
    return False


def file_state(
    path: Path,
    display: str,
    *,
    max_bytes: int = MAX_DIGEST_BYTES,
    database: bool = False,
    opener: Callable[[Path], int] | None = None,
) -> FileState:
    """The state of *path* now. A database with rows still in its write-ahead log
    or journal is ``unreadable``: the file alone does not say what it holds.

    *opener*, when given, is the only way *path* is looked at
    (``replay/_reach.py``): it returns a read descriptor or raises."""
    if not database:
        return _content_state(path, display, max_bytes, opener)
    if _pending_journal(path, opener):
        return FileState(display, STATE_UNREADABLE, database=True)
    return replace(_content_state(path, display, max_bytes, opener), database=True)


def _content_state(
    path: Path, display: str, max_bytes: int, opener: Callable[[Path], int] | None
) -> FileState:
    """Opened non-blocking (a FIFO is never waited on)."""
    try:
        fd = (
            os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
            if opener is None else opener(path)
        )
    except FileNotFoundError:
        return FileState(display, STATE_ABSENT)
    except (IsADirectoryError, CapsuleSpecialFileError):
        return FileState(display, STATE_NOT_REGULAR)
    except CapsuleEntryError:
        return FileState(display, STATE_UNREADABLE)
    except OSError:
        try:
            exists = os.path.lexists(path)
        except OSError:
            exists = True
        return FileState(display, STATE_UNREADABLE if exists else STATE_ABSENT)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return FileState(display, STATE_NOT_REGULAR)
        if info.st_size > max_bytes:
            return FileState(display, STATE_TOO_LARGE, size_bytes=info.st_size)
        digest = hashlib.sha256()
        size = 0
        with os.fdopen(fd, "rb", closefd=True) as fh:
            fd = -1
            while chunk := fh.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    return FileState(display, STATE_TOO_LARGE, size_bytes=size)
                digest.update(chunk)
        return FileState(display, STATE_FILE, "sha256:" + digest.hexdigest(), size)
    except OSError:
        return FileState(display, STATE_UNREADABLE)
    finally:
        if fd >= 0:
            os.close(fd)


def display_path(absolute: str, *, cwd: Path, home: Path) -> str:
    """How a written path is stored: relative to the working directory when under
    it, ``~/...`` when under the home directory, else absolute (the manifest's
    ``working_directory`` convention). Replay resolves it the same way."""
    pure = PurePosixPath(absolute)
    for base, prefix in ((cwd, ""), (home, "~/")):
        try:
            rel = pure.relative_to(PurePosixPath(os.path.abspath(base)))
        except ValueError:
            continue
        if str(rel) != ".":
            return prefix + rel.as_posix()
    return pure.as_posix()


def resolve_recorded_path(display: str, *, cwd: Path, home: Path) -> Path:
    """The inverse of :func:`display_path` against this run's directories."""
    if display.startswith("~/"):
        return home / display[2:]
    if display.startswith("/"):
        return Path(display)
    return cwd / display


# ── orchestrator side ────────────────────────────────────────────────────────


@dataclass
class FileEffectsRecord:
    """The content of ``file-effects.json``."""

    complete: bool
    files: list[FileState]
    reason: str | None = None
    #: Written paths not compared, each ``{path, rule, to?}``.
    excluded: list[dict[str, str]] = field(default_factory=list)
    #: What was observed to make the record.
    operations: tuple[str, ...] = OBSERVED_OPERATIONS


def render_record(record: FileEffectsRecord) -> str:
    doc: dict[str, Any] = {
        "schema": FILE_EFFECTS_SCHEMA,
        "observer": OBSERVER,
        "operations": list(record.operations),
        "complete": record.complete,
        "files": [f.as_dict() for f in record.files],
    }
    if record.excluded:
        doc["excluded"] = record.excluded
    if record.reason:
        doc["reason"] = record.reason
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def not_observed_record(reason: str) -> FileEffectsRecord:
    return FileEffectsRecord(complete=False, files=[], reason=reason)


def _handoff_names(capsule_dir: Path) -> list[str]:
    try:
        with os.scandir(capsule_dir) as entries:
            return sorted(e.name for e in entries if e.name.startswith(HANDOFF_PREFIX))
    except OSError:
        return []


@dataclass
class _Handoff:
    """What one process, or all of them together, reported."""

    paths: set[str] = field(default_factory=set)
    moves: set[tuple[str, str, bool]] = field(default_factory=set)
    removed: set[str] = field(default_factory=set)
    ruled: dict[str, str] = field(default_factory=dict)
    databases: set[str] = field(default_factory=set)
    writes: dict[str, int] = field(default_factory=dict)
    left: dict[str, tuple[int, bool]] = field(default_factory=dict)
    capped: bool = False
    forked: bool = False
    unobserved_child: bool = False


def _validated_handoff(raw: bytes) -> _Handoff:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidFileEffectsError("hand-off is not UTF-8 JSON") from without_document(exc)
    paths = doc.get("paths") if isinstance(doc, dict) else None
    capped = doc.get("capped") if isinstance(doc, dict) else None
    if not isinstance(paths, list) or not isinstance(capped, bool):
        raise InvalidFileEffectsError("hand-off has no paths list")
    keys = ("renamed", "removed", "ruled", "databases", "writes", "left")
    lists = {k: doc.get(k, []) for k in keys}
    if not all(isinstance(v, list) for v in lists.values()):
        raise InvalidFileEffectsError("hand-off renamed/removed/ruled/writes/left is not a list")
    flags = [doc.get("forked", False), doc.get("unobserved_child", False)]
    if not all(isinstance(f, bool) for f in flags):
        raise InvalidFileEffectsError("hand-off forked is not a boolean")
    writes, left = lists["writes"], lists["left"]
    if not (
        all(isinstance(w, list) and len(w) == 2 and type(w[1]) is int for w in writes)
        and all(isinstance(m, list) and len(m) == 3 and type(m[1]) is int for m in left)
    ):
        raise InvalidFileEffectsError("hand-off writes or left is not [path, ns(, is_dir)]")
    if max(len(v) for v in (paths, *lists.values())) > MAX_PATHS_PER_PROCESS:
        raise InvalidFileEffectsError("hand-off lists too many paths")
    moves = _moves(lists["renamed"])
    if len(moves) != len(lists["renamed"]):
        raise InvalidFileEffectsError("hand-off rename is not [source, target, is_dir]")
    ruled = lists["ruled"]
    if not all(
        isinstance(r, list) and len(r) == 2 and r[1] in (RULE_PROBE, RULE_BYTECODE)
        for r in ruled
    ):
        raise InvalidFileEffectsError("hand-off ruled is not [path, rule]")
    named = [
        *paths, *lists["removed"], *lists["databases"], *(w[0] for w in writes),
        *(m[0] for m in left), *(r[0] for r in ruled),
    ]
    for p in [*named, *(p for m in moves for p in m[:2])]:
        if not isinstance(p, str) or not p.startswith("/") or len(p) > MAX_PATH_CHARS:
            raise InvalidFileEffectsError("hand-off path is not an absolute path")
    return _Handoff(
        set(paths), set(moves), set(lists["removed"]), dict(ruled), set(lists["databases"]),
        {w[0]: w[1] for w in writes}, {m[0]: (m[1], bool(m[2])) for m in left}, capped, *flags,
    )


def collect_file_effects(
    capsule_dir: Path,
    *,
    cwd: Path,
    home: Path,
    digest: bool,
) -> FileEffectsRecord | None:
    """Read and remove every hand-off file; return the record, or ``None`` when no
    process was observed (a non-Python workload, or the loader did not run).

    Every reported path is kept: NovaFabric's own opens are never reported, and
    nothing is left out for where it is or what it is called (module docstring).
    *digest*: False under a runner whose paths name another filesystem; the
    hand-offs are still removed, and no record is returned (replay then cannot
    compare file effects: ``not_compared``).
    """
    names = _handoff_names(capsule_dir)
    started: set[str] = set()
    done: dict[str, bytes | None] = {}
    for index, name in enumerate(names):
        stem = name[len(HANDOFF_PREFIX):]
        if index < MAX_HANDOFF_FILES:
            if stem.endswith(_STARTED_SUFFIX):
                started.add(stem[: -len(_STARTED_SUFFIX)])
            elif stem.endswith(_DONE_SUFFIX):
                try:
                    done[stem[: -len(_DONE_SUFFIX)]] = read_capsule_file(
                        capsule_dir, name, max_bytes=MAX_HANDOFF_BYTES,
                        operation="the file-effects merge",
                    )
                except (OSError, CapsuleEntryError):
                    done[stem[: -len(_DONE_SUFFIX)]] = None
        try:
            os.unlink(capsule_dir / name)  # removes a link itself, never its target
        except OSError:
            pass
    if not started and not done or not digest:
        return None
    problems: list[str] = []
    if len(names) > MAX_HANDOFF_FILES:
        problems.append(f"more than {MAX_HANDOFF_FILES} hand-off files")
    missing = sorted(started - set(done))
    if missing:
        problems.append(
            f"{len(missing)} observed process(es) ended without handing off their "
            "writes (os._exit or a signal)"
        )
    seen = _Handoff()
    for pid in sorted(done):
        raw = done[pid]
        try:
            if raw is None:
                raise InvalidFileEffectsError("hand-off unreadable")
            one = _validated_handoff(raw)
        except InvalidFileEffectsError as exc:
            problems.append(f"process {pid}: {exc}")
            continue
        if one.capped:
            problems.append(
                f"process {pid} wrote, renamed or removed more than the observer keeps "
                f"({MAX_PATHS_PER_PROCESS}), or through a directory it could not resolve"
            )
        seen.paths |= one.paths
        seen.moves |= one.moves
        seen.removed |= one.removed
        seen.ruled.update(one.ruled)
        seen.databases |= one.databases
        for path, when in one.writes.items():
            seen.writes[path] = max(when, seen.writes.get(path, when))
        for path, (when, is_dir) in one.left.items():
            old = seen.left.get(path, (when, is_dir))
            seen.left[path] = (max(when, old[0]), is_dir or old[1])
        if one.unobserved_child:
            problems.append(
                f"process {pid} started a program whose file writes are not observed"
            )
        if one.forked:
            problems.append(
                f"process {pid} forked; what a forked child writes is not observed"
            )
    files, excluded = _effects(seen, cwd=cwd, home=home)
    if max(len(files), len(excluded)) > MAX_PATHS:
        problems.append(f"more than {MAX_PATHS} files written")
    by_display: dict[str, FileState] = {}
    for f in files[:MAX_PATHS]:
        by_display.setdefault(f.path, f)
    return FileEffectsRecord(
        complete=not problems,
        files=sorted(by_display.values(), key=lambda f: f.path),
        reason="; ".join(problems) or None,
        excluded=sorted(excluded[:MAX_PATHS], key=lambda e: e["path"]),
    )


def _lands(path: str, gone_to: dict[str, str], removed: set[str]) -> str | None:
    """Where a renamed file ended up, when it is there to be compared: ``None`` when
    a removal touched any step of the way, or no file is at the end."""
    steps = {path}
    while path in gone_to:
        path = gone_to[path]
        if path in steps:
            return None
        steps.add(path)
    if steps & removed or scope_rule(path) is not None or not os.path.isfile(path):
        return None
    return path


def _held(seen: _Handoff) -> set[str]:
    """Paths that hold what was last written: nothing was renamed away from the path
    (or from a directory above it) after its last write, in any process."""
    out: set[str] = set()
    for path, wrote in seen.writes.items():
        left, here = -1, path
        while True:
            hit = seen.left.get(here)
            if hit is not None and (here == path or hit[1]):
                left = max(left, hit[0])
            above = os.path.dirname(here)
            if above == here:
                break
            here = above
        if wrote >= left:
            out.add(path)
    return out


def _effects(
    seen: _Handoff, *, cwd: Path, home: Path
) -> tuple[list[FileState], list[dict[str, str]]]:
    """What became of each path the run changed: its state to compare, or the rule
    that excludes it. No rule, and not there to compare: unknown."""
    moves = {m for m in seen.moves if not all(scope_rule(p) for p in m[:2])}
    scoped = {p for p in seen.paths | seen.removed if scope_rule(p)}
    produced, gone_to = follow_renames(seen.paths - scoped, moves)
    databases = seen.databases | {t for source, t, _ in moves if source in seen.databases}
    sources = {source for source, _, is_dir in moves if not is_dir}
    removed = seen.removed - scoped
    holds = _held(seen)
    files: list[FileState] = []
    excluded = [
        {"path": display_path(path, cwd=cwd, home=home), "rule": RULE_DEVICE}
        for path in scoped
    ]
    excluded += [
        {"path": display_path(path, cwd=cwd, home=home), "rule": rule}
        for path, rule in seen.ruled.items()
        if path not in produced and path not in removed  # else also the workload's own
    ]
    for path in sorted(produced | removed | sources):
        if scope_rule(path):
            continue
        shown = display_path(path, cwd=cwd, home=home)
        state = file_state(Path(path), shown, database=path in databases)
        moved = path in gone_to or path in sources
        if state.state != STATE_ABSENT:
            if path in produced:  # else a removal that did not happen: no effect
                files.append(state)
        elif path in produced and (moved or path in removed):
            # Written again after it was moved: the move does not explain its absence.
            explains = moved and path not in removed and path not in holds
            target = _lands(path, gone_to, removed) if explains else None
            if target is None:  # written, then discarded: its content cannot be compared
                files.append(FileState(shown, STATE_ABSENT, via=VIA_DISCARDED))
            else:
                excluded.append({
                    "path": shown, "rule": RULE_MOVED,
                    "to": display_path(target, cwd=cwd, home=home),
                })
        elif moved or path in removed:
            files.append(FileState(shown, STATE_ABSENT, via=VIA_RENAMED if moved else VIA_REMOVED))
        else:
            files.append(state)  # absent, and nothing observed says why
    return files, excluded


# ── replay side ──────────────────────────────────────────────────────────────


def parse_record(raw: bytes) -> FileEffectsRecord:
    """``file-effects.json`` bytes as a record; raises :class:`InvalidFileEffectsError`."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidFileEffectsError(
            "file-effects.json is not UTF-8 JSON"
        ) from without_document(exc)
    if not isinstance(doc, dict) or doc.get("schema") != FILE_EFFECTS_SCHEMA:
        raise InvalidFileEffectsError("file-effects.json has an unknown schema")
    complete, files, reason = doc.get("complete"), doc.get("files"), doc.get("reason")
    if not isinstance(complete, bool) or not isinstance(files, list):
        raise InvalidFileEffectsError("file-effects.json lacks complete/files")
    if len(files) > MAX_PATHS:
        raise InvalidFileEffectsError("file-effects.json lists too many files")
    out: list[FileState] = []
    for entry in files:
        if not isinstance(entry, dict):
            raise InvalidFileEffectsError("a files entry is not an object")
        path, state = entry.get("path"), entry.get("state")
        sha, size = entry.get("sha256"), entry.get("size_bytes")
        if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
            raise InvalidFileEffectsError("a files entry has no path")
        if state not in _STATES:
            raise InvalidFileEffectsError(f"unknown file state {state!r}")
        if state == STATE_FILE and not (isinstance(sha, str) and sha.startswith("sha256:")):
            raise InvalidFileEffectsError(f"{path}: a file entry without a sha256")
        if size is not None and (type(size) is not int or size < 0):
            raise InvalidFileEffectsError(f"{path}: invalid size_bytes")
        via = entry.get("via")
        if via is not None and (via not in _VIA or state != STATE_ABSENT):
            raise InvalidFileEffectsError(f"{path}: invalid via")
        database = entry.get("database", False)
        if not isinstance(database, bool):
            raise InvalidFileEffectsError(f"{path}: invalid database")
        out.append(
            FileState(path, state, sha if isinstance(sha, str) else None, size, via, database)
        )
    excluded = doc.get("excluded", [])
    if not isinstance(excluded, list) or len(excluded) > MAX_PATHS:
        raise InvalidFileEffectsError("file-effects.json excluded is not a bounded list")
    for entry in excluded:
        if not (
            isinstance(entry, dict) and set(entry) <= {"path", "rule", "to"}
            and all(isinstance(v, str) and 0 < len(v) <= MAX_PATH_CHARS for v in entry.values())
            and "path" in entry and entry.get("rule") in _EXCLUSION_RULES
        ):
            raise InvalidFileEffectsError("an excluded entry is not {path, rule, to?}")
    operations = doc.get("operations", [])
    if not isinstance(operations, list) or not all(isinstance(o, str) for o in operations):
        raise InvalidFileEffectsError("file-effects.json operations is not a list of names")
    return FileEffectsRecord(
        complete=complete, files=out, reason=reason if isinstance(reason, str) else None,
        excluded=excluded, operations=tuple(operations),
    )
