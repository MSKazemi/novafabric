"""Which capture hooks were active in the workload's Python processes (experimental).

``nova capture`` installs its hooks inside the workload's own interpreter, where the
orchestrator cannot see them. A workload that is not Python, an interpreter started with
``-I``, or an image without NovaFabric runs with no hook at all, and its capsule used to
look like the one of a hooked program that made no call: ``model_call_count: 0``. This
matters most where nobody watches stderr, such as a Kubernetes Job whose pod runs
``nova capture`` itself.

* **workload side** -- :func:`start_hooks_report`, called by the loader, writes the names
  of the hooks that are in place to
  ``<capsule>/.capture-hooks.workload.<pid>-<random>.json`` as soon as they are installed,
  so a process that is killed has still reported. (The random part: two containers on one
  shared directory can both be pid 1.) With ``--fast-emit`` a hook is only installed when
  its SDK is imported, so the process updates its file at exit. The loader's text comes
  from the NovaFabric on the host. An older one does not call this function, and must not:
  it would seal the file, which it does not know.
* **orchestrator side** -- :func:`collect_active_hooks` reads and removes the files, and
  :func:`wire_capture_metadata` turns them into the capsule's ``metadata``.

A report comes from the process being recorded, so it is untrusted: files are bounded,
no link is followed, and only the names in :data:`HOOK_NAMES` are accepted. Everything
is fail-open (ADR-0021).

What it does **not** say: that every process had hooks (a child that is not Python reports
nothing), or that a listed hook saw every call.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import secrets
from collections.abc import Collection
from pathlib import Path
from typing import Final

from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_file_for_write,
    read_capsule_file,
)

__all__ = [
    "HOOK_NAMES",
    "WIRE_CAPTURE_HOOKS_KEY",
    "collect_active_hooks",
    "report_active_hooks",
    "start_hooks_report",
    "update_report",
    "wire_capture_metadata",
]

_log = logging.getLogger(__name__)

#: File-name prefix of a per-process report in the capsule root.
HOOKS_PREFIX: Final[str] = ".capture-hooks.workload."
_SUFFIX: Final[str] = ".json"

#: Reports read per capsule, and bytes per report. More are removed unread: the names
#: are a union, and thousands of processes of one run rarely differ.
MAX_REPORTS: Final[int] = 1024
MAX_REPORT_BYTES: Final[int] = 4096

#: Stands for any third-party hook (``novafabric.hooks`` entry points); its own name is
#: free text of another package, so it is not copied into the capsule.
PLUGIN: Final[str] = "plugin"

#: The names a report may hold: the module each built-in hook patches or serves, in the
#: order of ``capture/hooks/__init__.py:_BUILT_IN_HOOKS`` (a test pins the two), then
#: :data:`PLUGIN`. Repeated here so the orchestrator need not import the hooks.
HOOK_NAMES: Final[tuple[str, ...]] = (
    "openai",
    "anthropic",
    "mcp",
    "novafabric.capture.record",
    "google.adk",
    "agents",
    "langchain_core",
    "pydantic_ai",
    "requests",
    "httpx",
    "httpx2",
    "aiohttp",
    "urllib3",
    "urllib.request",
    PLUGIN,
)

#: The manifest ``metadata`` key that lists the active hooks, separated by ``", "``.
WIRE_CAPTURE_HOOKS_KEY: Final[str] = "wire_capture_hooks"

_RECORDED = (
    "calls were recorded all the same, for example by nova api-proxy or by an older "
    "NovaFabric in the workload's environment, but other calls may be missing"
)
_ZERO = "a model_call_count or tool_call_count of 0 does not mean that no call was made"
_NOT_REPORTED = (
    "no process of this run reported its capture hooks: the workload is not a Python "
    "program, its interpreter skipped the hook loader (python -I, -E or -S), or its "
    "environment has no NovaFabric or an older one, or its report was not readable"
)
_NONE_ACTIVE = (
    "the workload's Python processes loaded NovaFabric, but no capture hook was in place "
    "(with --fast-emit a hook is installed only when the workload imports its SDK)"
)


# ── workload side ────────────────────────────────────────────────────────────


def _payload(hooks: Collection[str]) -> bytes:
    return (json.dumps({"hooks": [h for h in HOOK_NAMES if h in hooks]}) + "\n").encode()


def report_active_hooks(capsule_dir: Path, hooks: Collection[str]) -> Path | None:
    """Write this process's report. Returns the file, or ``None``. Never raises."""
    name = f"{HOOKS_PREFIX}{os.getpid()}-{secrets.token_hex(4)}{_SUFFIX}"
    try:
        with open_capsule_file_for_write(
            capsule_dir, name, mode="x", operation="the capture-hooks report"
        ) as handle:
            handle.write(_payload(hooks))
    except Exception as exc:  # noqa: BLE001 -- the workload goes on unreported
        _log.warning("capture_hooks_not_reported", extra={"error_type": type(exc).__name__})
        return None
    return Path(capsule_dir) / name


def update_report(report: Path, hooks: Collection[str]) -> None:
    """Replace what *report* says. Never raises.

    The file must still be there: making it again would write into a capsule that was
    finalised in the meantime.
    """
    try:
        fd = os.open(report, os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "wb") as handle:
            handle.write(_payload(hooks))
    except OSError:
        _log.debug("capture: the hooks report was not updated", exc_info=True)


def start_hooks_report(capsule_dir: Path) -> None:
    """Report this process's hooks now, and again at interpreter exit. Never raises."""
    try:
        from novafabric.capture.hooks import active_hooks

        report = report_active_hooks(Path(capsule_dir), active_hooks())
        if report is not None:
            atexit.register(_report_at_exit, report, os.getpid())
    except Exception as exc:  # noqa: BLE001 -- the workload goes on unreported
        _log.warning("capture_hooks_not_reported", extra={"error_type": type(exc).__name__})


def _report_at_exit(report: Path, registered_pid: int) -> None:
    if os.getpid() != registered_pid:
        return  # a fork() child: the file belongs to its parent
    try:
        from novafabric.capture.hooks import active_hooks

        update_report(report, active_hooks())
    except Exception:  # noqa: BLE001 -- what was reported at the start stands
        _log.debug("capture: the hooks report was not updated", exc_info=True)


# ── orchestrator side ────────────────────────────────────────────────────────


def _read_report(capsule_dir: Path, name: str) -> list[str] | None:
    try:
        doc = json.loads(read_capsule_file(
            capsule_dir, name, max_bytes=MAX_REPORT_BYTES, operation="the capture-hooks report",
        ))
    except (OSError, CapsuleEntryError, ValueError, RecursionError):
        doc = None
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    if not isinstance(hooks, list) or not all(h in HOOK_NAMES for h in hooks):
        _log.warning("capture_hooks_report_ignored", extra={"file": name})
        return None
    return hooks


def collect_active_hooks(capsule_dir: Path) -> tuple[str, ...] | None:
    """The hooks at least one workload process had in place, and remove the reports.

    ``None`` when no process reported, which is not the same as an empty tuple: a process
    that reported none did load NovaFabric. Never raises.
    """
    seen: set[str] = set()
    reported = False
    try:
        with os.scandir(capsule_dir) as entries:
            names = sorted(
                e.name for e in entries
                if e.name.startswith(HOOKS_PREFIX) and e.name.endswith(_SUFFIX)
            )
        for index, name in enumerate(names):
            hooks = _read_report(capsule_dir, name) if index < MAX_REPORTS else None
            if hooks is not None:
                reported = True
                seen.update(hooks)
            try:
                os.unlink(capsule_dir / name)  # removes a link itself, never its target
            except OSError:
                pass
    except Exception as exc:  # noqa: BLE001 -- capture is fail-open
        _log.warning("capture_hooks_not_collected", extra={"error_type": type(exc).__name__})
    return tuple(h for h in HOOK_NAMES if h in seen) if reported else None


def wire_capture_metadata(
    hooks: tuple[str, ...] | None, *, calls_recorded: bool = False
) -> dict[str, str]:
    """The ``capsule.yaml`` ``metadata`` entries for what :func:`collect_active_hooks` found.

    *calls_recorded*: the capsule holds a model or tool call, so something did record,
    and the reason does not explain a count of 0.

    With hooks there is no ``wire_capture`` value: ``installed`` and its siblings also
    claim that no record was lost (``capture/hooks:wire_capture_state``), which a list of
    names does not show.
    """
    if hooks:
        return {WIRE_CAPTURE_HOOKS_KEY: ", ".join(hooks)}
    state, why = (
        ("not-reported", _NOT_REPORTED) if hooks is None else ("none-active", _NONE_ACTIVE)
    )
    return {
        "wire_capture": state,
        "wire_capture_reason": f"{why}; {_RECORDED if calls_recorded else _ZERO}",
    }
