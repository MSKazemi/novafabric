"""The ``git`` object of a capsule: commit, branch and whether anything is uncommitted.

Opt-in and experimental: nothing is read, and no process starts, unless
``NOVAFABRIC_CAPTURE_GIT`` is ``on``. The object is what git said about the directory
``nova capture`` started in, just before the workload ran. If one of the three facts
is not certain, there is no object at all: the reason is logged, never a guess written.

The directory can be somebody else's repository, and git runs programs that a
repository's own config names. So git is started with the file system monitor, hooks,
content filters and every transport switched off, does not look inside submodules,
takes no optional lock, asks nothing, and has :data:`TIME_LIMIT_S` for all its calls
together. A filter that is switched off can make an unchanged file look changed;
such a file decides nothing here.
"""

from __future__ import annotations

import logging
import os
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Final

from novafabric.capture.run_settings import _OFF_VALUES, _ON_VALUES
from novafabric.capture.secrets import scan_text_rule_ids

#: Switch: ``on``/``1``/``true``/``yes`` records the ``git`` object. Default: off.
GIT_CAPTURE_ENV: Final[str] = "NOVAFABRIC_CAPTURE_GIT"
#: The longest git may hold up the start of the workload, over all its calls.
TIME_LIMIT_S: Final[float] = 3.0
_OUTPUT_LIMIT: Final[int] = 64 * 1024 * 1024
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SAFE_OPTIONS = (
    "--no-pager", "--no-optional-locks", "--literal-pathspecs",
    "-c", "core.fsmonitor=false",
    "-c", f"core.hooksPath={os.devnull}",
    "-c", "status.submoduleSummary=false",
)
_log = logging.getLogger(__name__)


class _NotDetermined(Exception):
    """Why there is no ``git`` object. Holds no text from the repository."""


def git_context(directory: Path) -> dict[str, str | bool] | None:
    """``commit_sha``, ``branch`` and ``dirty`` of *directory*, or None. Never raises."""
    wanted = os.environ.get(GIT_CAPTURE_ENV, "").strip().lower()
    if not wanted or wanted in _OFF_VALUES:
        return None
    if wanted not in _ON_VALUES:
        _log.warning("capture: unknown %s value; git is not recorded (use on or off)",
                     GIT_CAPTURE_ENV)
        return None
    try:
        # Outside a repository no process starts.
        if not any(os.path.lexists(d / ".git") for d in (directory, *directory.parents)):
            raise _NotDetermined("the working directory is not in a git repository")
        return _Git(directory).context()
    except _NotDetermined as exc:
        reason = str(exc)
    except Exception as exc:  # noqa: BLE001 -- capture never blocks the workload
        reason = type(exc).__name__
    _log.warning("capture: git is not recorded in the capsule: %s", reason)
    return None


class _Git:
    def __init__(self, directory: Path) -> None:
        program = shutil.which("git")
        # A relative PATH entry could name a program inside the repository.
        if os.name != "posix" or program is None or not os.path.isabs(program):
            raise _NotDetermined("no usable git program on PATH")
        self._program = program
        self._directory = directory
        self._deadline = time.monotonic() + TIME_LIMIT_S
        self._options = list(_SAFE_OPTIONS)
        # GIT_DIR and the like would point git at another repository.
        self._env = {
            name: value for name, value in os.environ.items()
            if not name.startswith("GIT_") or name == "GIT_CEILING_DIRECTORIES"
        }
        self._env.update(
            LC_ALL="C",
            GIT_TERMINAL_PROMPT="0",
            # An empty list allows none: a partial clone would fetch what it lacks.
            GIT_ALLOW_PROTOCOL="",
            GIT_NO_LAZY_FETCH="1",
        )

    def context(self) -> dict[str, str | bool]:
        filters = self._switch_filters_off()
        status = self._output(
            "status", "--porcelain=v2", "-z", "--branch", "--no-ahead-behind",
            "--no-renames", "--untracked-files=normal", "--ignore-submodules=dirty",
        )
        head: dict[str, str] = {}
        entries: list[str] = []
        for part in status.split("\0"):
            if part.startswith("# "):
                name, _, value = part[2:].partition(" ")
                head[name] = value
            elif part:
                entries.append(part)
        commit, branch = head.get("branch.oid", ""), head.get("branch.head", "")
        if not _COMMIT.fullmatch(commit) or not branch:
            raise _NotDetermined("the repository has no commit yet")
        if not branch.isprintable() or scan_text_rule_ids(f"{commit}\n{branch}"):
            # It would be stored as a redaction marker, which names no commit.
            raise _NotDetermined("the commit or branch name reads like a secret")
        return {
            "commit_sha": commit,
            "branch": "HEAD" if branch == "(detached)" else branch,
            "dirty": self._dirty(entries, filters),
        }

    def _dirty(self, entries: list[str], filters: frozenset[str]) -> bool:
        in_doubt = []
        for entry in entries:
            path = _path_with_other_content(entry)
            if path is None or not filters:
                return True
            in_doubt.append(path)
        if in_doubt:
            top = self._output("rev-parse", "--show-toplevel").removesuffix("\n")
            answer = self._output(
                "-C", top, "check-attr", "-z", "--stdin", "filter",
                stdin="".join(f"{path}\0" for path in in_doubt),
            )
            if any(name not in filters for name in answer.split("\0")[2::3]):
                return True
            raise _NotDetermined("only the repository's content filters can tell what changed")
        tracked = self._output("ls-files", "--stage", "-z")
        if tracked.startswith("160000 ") or "\x00160000 " in tracked:
            raise _NotDetermined("the repository has submodules, which are not looked into")
        return False

    def _switch_filters_off(self) -> frozenset[str]:
        """Override every content filter in any config; returns their names."""
        code, listed = self._run("config", "-z", "--name-only", "--get-regexp", r"^filter\.")
        if code not in (0, 1):  # 1: there is none
            raise _NotDetermined("git could not read its configuration")
        names = frozenset(
            key[len("filter."):].rpartition(".")[0] for key in listed.split("\0") if key
        )
        for name in names:
            if "=" in name:  # ``-c`` cannot name it
                raise _NotDetermined("a content filter cannot be switched off")
            for setting in ("clean=", "smudge=", "process=", "required=false"):
                self._options += ["-c", f"filter.{name}.{setting}"]
        return names

    def _output(self, *args: str, stdin: str = "") -> str:
        code, output = self._run(*args, stdin=stdin)
        if code:
            raise _NotDetermined(
                f"git gave no answer (exit code {code}); run `git status` in that directory "
                "to see why, for example another owner"
            )
        return output

    def _run(self, *args: str, stdin: str = "") -> tuple[int, str]:
        with tempfile.TemporaryFile() as given:
            given.write(os.fsencode(stdin))
            given.seek(0)
            process = subprocess.Popen(  # noqa: S603 -- an argument list, no shell
                [self._program, *self._options, *args],
                cwd=self._directory, env=self._env, start_new_session=True,
                stdin=given, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        try:
            output = self._read(process)
            code = process.wait(timeout=max(0.0, self._deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise _NotDetermined(f"git took longer than {TIME_LIMIT_S:g} s") from None
        finally:
            if process.poll() is None:
                _kill(process)
            if process.stdout is not None:
                process.stdout.close()
        return code, os.fsdecode(output)

    def _read(self, process: subprocess.Popen[bytes]) -> bytes:
        assert process.stdout is not None  # noqa: S101 -- PIPE above
        output = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if not selector.select(max(0.0, self._deadline - time.monotonic())):
                    raise subprocess.TimeoutExpired("git", TIME_LIMIT_S)
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    return bytes(output)
                output += chunk
                if len(output) > _OUTPUT_LIMIT:
                    raise _NotDetermined("git's answer is too long")


def _path_with_other_content(entry: str) -> str | None:
    """The path, if the entry only says that a file's content differs from the index.

    That is the one answer a switched-off filter can make wrong. None for every other
    entry (staged, deleted, untracked, unmerged, another mode or submodule commit).
    """
    if not entry.startswith("1 "):
        return None
    _, changed, submodule, _, mode_index, mode_file, _, _, path = entry.split(" ", 8)
    if changed != ".M" or submodule != "N..." or mode_index != mode_file:
        return None
    return path


def _kill(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=0.5)
    except (OSError, subprocess.TimeoutExpired):
        pass  # stuck in the kernel, on a dead network mount: leave it behind
