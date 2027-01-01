# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Resolve a capsule reference that is either a path or a bare run id.

``nova capture`` ends by printing ``(run_id=01KZ…)``, so the run id is the thing a
user has in hand and the thing they paste into the next command. Until now every
capsule-taking command accepted only a directory path, which meant the documented
first run did not work: the README's ``nova replay <run_id> --mode forensic`` failed
with "Not a valid capsule directory", and ``docs/getting-started.md`` had to
reconstruct the path with ``RUN=.novafabric/capsules/$(ls -t …)`` — a line that
resolved to nothing, because capsules are written under ``$HOME`` and that path is
relative to the working directory.

Accepting the id directly removes the reconstruction step rather than documenting it
more carefully.

**A path always wins.** If the reference names an existing capsule directory it is
used as given, and no lookup happens. That ordering matters: it keeps every existing
invocation byte-identical in behaviour, so this widens the accepted input without
changing any input that already worked. Only a reference that is *not* a usable path
is treated as an id.

**Fallback locations (bounded, explicit).** ``nova capture`` writes under
:func:`~novafabric._paths.default_capsule_dir`, but the framework adapters, the
in-process ``CaptureOrchestrator`` and the proxies write a project-local
``./.novafabric/runs/`` (adapters: ``$NOVAFABRIC_HOME/runs`` when that is set) —
the documented SDK default (``docs/README.md`` "Default storage paths"). So when the
caller did not name a capsule store, a bare id is also looked up in
:func:`~novafabric._paths.adapter_default_runs_dir` and
:func:`~novafabric._paths.project_runs_dir`. At most three directories, never a
filesystem walk. A hit outside the configured store is announced on stderr; an id
found in more than one of them is an error naming every match, never a silent pick.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from novafabric._capsule_incomplete import (
    RECOVERED_NAME,
    holds_unredacted_streams,
    incomplete_capsule_kind,
    proxy_only_recorder,
    recovery_needs_legacy,
    unfinished_call_text,
)
from novafabric._command_line import Option, nova_command
from novafabric._paths import adapter_default_runs_dir, default_capsule_dir, project_runs_dir
from novafabric._safe_path import is_safe_path_segment, named_directory

__all__ = [
    "AmbiguousCapsuleRefError",
    "CapsuleRefError",
    "UnfinishedCapsuleRefError",
    "capsule_path_field",
    "capsule_run_id",
    "resolve_capsule_ref",
]


class CapsuleRefError(ValueError):
    """A capsule reference matched neither a capsule directory nor a known run id.

    Carries the rendered, user-facing message; callers print it and exit non-zero
    rather than re-deriving the wording.
    """


class AmbiguousCapsuleRefError(CapsuleRefError):
    """A bare run id names a capsule in more than one searched directory.

    A subclass, so every caller that already reports :class:`CapsuleRefError`
    reports this too — but distinguishable by callers (``nova validate``) that
    swallow a plain miss to try another interpretation of the argument. Picking
    one copy silently would let two commands read two different capsules.
    """

    def __init__(self, message: str, matches: list[Path]) -> None:
        super().__init__(message)
        self.matches = matches


class UnfinishedCapsuleRefError(CapsuleRefError):
    """The reference names a run whose capture never wrote ``capsule.yaml``.

    Its folder is there, so "no capsule" would send the user looking for a wrong path.
    ``path`` is that folder, for a command that reports on an unfinished run itself.
    """

    def __init__(self, ref: str, path: Path) -> None:
        super().__init__(_unfinished_message(ref, path))
        self.path = path


def _is_capsule_dir(path: Path) -> bool:
    return path.is_dir() and (path / "capsule.yaml").is_file()


def _stderr_notice(message: str) -> None:
    sys.stderr.write(message + "\n")


def _search_dirs(capsule_dir: Path | None) -> list[Path]:
    """The bounded list of stores a bare id is looked up in, primary first.

    An explicit ``capsule_dir`` (e.g. a ``--capsule-dir`` option) is the only
    store searched: the user said where to look. Otherwise the configured store,
    then the two adapter/SDK defaults, de-duplicated by resolved path so a store
    configured *as* ``./.novafabric/runs`` is not reported as ambiguous with itself.
    """
    if capsule_dir is not None:
        return [capsule_dir]
    dirs: list[Path] = []
    seen: set[Path] = set()
    for d in (default_capsule_dir(), adapter_default_runs_dir(), project_runs_dir()):
        key = d.resolve()
        if key not in seen:
            seen.add(key)
            dirs.append(d)
    return dirs


def resolve_capsule_ref(
    ref: str,
    *,
    capsule_dir: Path | None = None,
    notify: Callable[[str], None] = _stderr_notice,
) -> Path:
    """Return the capsule directory for ``ref``.

    ``ref`` may be a path to a capsule directory (absolute or relative), or a bare
    run id resolved against ``capsule_dir`` — by default
    :func:`novafabric._paths.default_capsule_dir`, so ``NOVAFABRIC_CAPSULE_DIR`` and
    ``NOVAFABRIC_HOME`` are honoured without the caller thinking about it, then the
    adapter/SDK default directories (see the module docstring). ``notify`` receives
    one line when the capsule was found outside the configured store.

    Pass ``ref`` as it was typed. ``./<id>`` and ``<id>/`` are paths, and a ``Path`` has lost
    the part that says so; one passed in spite of the annotation is never looked up as an id.

    Raises:
        AmbiguousCapsuleRefError: the id exists in more than one searched store.
        UnfinishedCapsuleRefError: the folder is there, but its capture never finished.
        CapsuleRefError: with a message naming every directory that was searched.
    """
    candidate = Path(ref)

    # A usable path wins outright — never look up an id when the user gave a path.
    if _is_capsule_dir(candidate):
        return named_directory(candidate)

    # Only a single path segment can be a run id; "a/b" is a path the user got wrong,
    # and reporting it as an unknown id would be actively misleading.
    looks_like_id = is_safe_path_segment(ref)

    searched = _search_dirs(capsule_dir)
    if looks_like_id:
        matches = [d / candidate.name for d in searched if _is_capsule_dir(d / candidate.name)]
        if len(matches) > 1:
            raise AmbiguousCapsuleRefError(_ambiguous_message(str(ref), matches), matches)
        if matches:
            found = matches[0]
            if found.parent != searched[0]:
                notify(
                    f"note: run {candidate.name} found in {found.parent} "
                    f"(the adapter/SDK default), not in the configured capsule "
                    f"directory {searched[0]}"
                )
            return found

    in_stores = [d / candidate.name for d in searched] if looks_like_id else []
    for path in (candidate, *in_stores):
        if incomplete_capsule_kind(path) == "no-manifest":
            raise UnfinishedCapsuleRefError(str(ref), path)
    raise CapsuleRefError(_not_found_message(str(ref), searched, looks_like_id=looks_like_id))


def capsule_path_field(capsule_dir: Path) -> dict[str, str]:
    """``capsule_path`` for a JSON report: the directory that was read, links resolved.

    A run id is looked up in the store, so the id alone does not say which copy was read.
    """
    return {"capsule_path": os.path.realpath(capsule_dir)}


def capsule_run_id(ref: str, *, capsule_dir: Path | None = None) -> str:
    """The run id a store keyed by capsule (the promote bundle store) uses for ``ref``.

    A reference that names a capsule directory, by path or by id, gives that
    directory's name (links resolved: ``runs/latest`` gives the run it points to),
    which is how a bare id finds it again. So ``nova seal propose
    .novafabric/runs/01KZ…`` and ``nova seal verify 01KZ…`` name the same bundles.
    A bare id that names no capsule (or several) is returned as given, so a
    command can still report on bundles whose capsule is gone.

    Raises:
        CapsuleRefError: ``ref`` is a path (not one safe name) that names no
            finished capsule, or names a directory whose name cannot be a run id.
    """
    text = str(ref)
    try:
        found = resolve_capsule_ref(ref, capsule_dir=capsule_dir, notify=lambda _msg: None)
    except CapsuleRefError as exc:  # also AmbiguousCapsuleRefError: the id is still the key
        if is_safe_path_segment(text):
            return text
        if isinstance(exc, UnfinishedCapsuleRefError):
            raise
        raise CapsuleRefError(
            f"capsule id must be a run id, not a path: no capsule at {text}"
        ) from None
    name = found.resolve().name
    if not is_safe_path_segment(name):
        raise CapsuleRefError(
            f"capsule id must be a run id: the directory name {name!r} of {text} is not one"
        )
    return name


def _ambiguous_message(ref: str, matches: list[Path]) -> str:
    listed = "\n".join(f"    {m}" for m in matches)
    return (
        f"Run id '{ref}' is ambiguous — a capsule with that id exists in "
        f"{len(matches)} places:\n{listed}\n"
        f"  Pass the capsule directory path instead of the id."
    )


def _unfinished_message(ref: str, path: Path) -> str:
    """Say that the run is there but unfinished, and what can be done about it."""
    from novafabric.capture import _run_lock  # noqa: PLC0415

    real = path.resolve()
    lock = _run_lock.lock_path(real.parent, real.name)
    proxy = proxy_only_recorder(path)
    if os.path.lexists(lock) and (_run_lock.is_held(lock) or _run_lock.group_alive(lock)):
        if proxy is not None:
            return (
                f"Run '{ref}' has no capsule.yaml: {proxy} is still recording into {path}, "
                "and a proxy writes none.\n"
                "  A command that needs a finished run refuses it, also after the proxy stops."
            )
        return (
            f"Run '{ref}' has not finished: {path} has no capsule.yaml yet, and its "
            "capture is still running.\n"
            "  Try again when it has ended."
        )
    head = (
        f"Run '{ref}' never finished: the folder {path} exists, but it has no capsule.yaml "
        "(the capture was killed, or a write failed)."
    )
    if proxy is not None:
        head = (
            f"Run '{ref}' is not a finished run: the folder {path} has no capsule.yaml. Its "
            f"records are from {proxy}, and a proxy writes none."
        )
    call = unfinished_call_text(path)
    if call is not None:
        head += f"\n  The call recorded at its start: {call}"
    if os.path.lexists(path / RECOVERED_NAME):
        return f"{head}\n  It was recovered already and stays incomplete: capture the run again."
    if not holds_unredacted_streams(path):
        return f"{head}\n  It recorded nothing, so there is nothing to recover."
    options: list[Option] = ["--recover"]
    if real.parent != default_capsule_dir().resolve():
        options.append(("--capsules", real.parent))
    when = ""
    if recovery_needs_legacy(path):
        options.append("--legacy")
        when = " once nothing writes to it any more"
    command = nova_command("nova doctor", options=options)
    return (
        f"{head}\n"
        f"  To recover what was recorded{when}, with its secrets masked: {command}\n"
        "  It stays incomplete, so a command that needs a finished run still refuses it."
    )


def _not_found_message(ref: str, searched: list[Path], *, looks_like_id: bool) -> str:
    """Say which of the two lookups failed, and where to look.

    A bare "not a valid capsule directory" gives no way forward when the user pasted
    the run id the tool itself just printed. The hint names the directories rather
    than a command, because there is no single "list my capsules" subcommand to point
    at and a hint that names a command which does not exist is worse than none.
    """
    if not looks_like_id:
        there = "\n  The folder exists, but it has no capsule.yaml." if Path(ref).is_dir() else ""
        return f"No capsule at path: {ref}{there}"

    base, *fallbacks = searched
    also = "".join(f"\n  Also searched (adapter/SDK default): {d}" for d in fallbacks)
    return (
        f"No capsule found for '{ref}'.\n"
        f"  Not a capsule directory here, and no run with that id in: {base}"
        f"{also}\n"
        f"  Captured runs live there — check the id, pass the capsule directory path, "
        f"or set NOVAFABRIC_CAPSULE_DIR if they are stored elsewhere."
    )
