from __future__ import annotations

import functools
import importlib
import importlib.util
import logging
import os
import sys
import threading
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from novafabric.capture import _locks
from novafabric.capture._locks import CaptureLock
from novafabric.capture.hooks import _lifecycle

if TYPE_CHECKING:
    from types import ModuleType

    from novafabric.capture.capsule import CapsuleWriter

_log = logging.getLogger(__name__)

_installed: list[object] = []

# Tracks whether install_all() set the EventRecorder singleton itself (vs an
# orchestrator that manages its own recorder lifecycle). Only when we set it do
# we clear it in uninstall_all() — so we never clobber an externally-owned one.
#: The recorder ``install_all()`` installed, or None. Holds the object rather
#: than a bool so ``uninstall_all()`` can clear by identity: the flag alone
#: only records that *we* set one, not that ours is still the one installed.
_recorder_set_by_install: object | None = None

# ── One patch layer, shared by every live capture (ADR-0224) ───────────────
#
# `_installed` is process-global. The first capture installs the layer; a
# capture that starts while it is up installs nothing and binds its own
# task-scoped recorder and writer; the layer is removed when the last live
# capture is released. Which capture a record belongs to is
# decided when it is written (`_lifecycle`), never by which capture happened to
# install the hooks. The first capture's token is still the "owner" token: it
# says who the wire_capture marker treats as contended.
_HOOK_OWNER_LOCK = CaptureLock()
_hook_owner: str | None = None

#: Held while the layer is installed or removed, so that a capture never claims a
#: layer that another thread is taking down. Reentrant: the garbage collector can
#: release an abandoned stream's capture on a thread that already holds it.
_LAYER_LOCK = CaptureLock()
#: How long a new capture waits for it: installing imports SDKs, which can be slow.
_INSTALL_WAIT_S = 60.0
# Read at each use: a forked child replaces both.
#: True while hooks of the layer wait for the import of their SDK.
_deferred_layer = False
#: The span id the installed hooks were built with.
_layer_span_id = ""
#: Installed plugins with the writer each was built with.
_plugin_writers: list[tuple[object, _lifecycle.LayerWriter]] = []
#: True once the layer records less than it did: a plugin had to be removed from it.
_layer_incomplete = False
#: SDKs whose hook failed to install on this layer: every capture it serves lacks them.
_failed_hooks: set[str] = set()
#: SDKs whose failure was logged, once each: the layer is installed for every capture.
_warned_hooks: set[str] = set()
#: True in a child forked while another thread was installing or removing the layer.
_fork_interrupted = False
#: The thread installing or removing the layer right now, if any.
_layer_changer: int | None = None

# ── Token contract (ADR-0224 D3, phase 2 — 2026-08-29) ─────────────────────
#
# Phase 1's token had two states: a non-empty string (you own the hooks) and
# ``""`` (you lost the race, nothing was installed and nothing is yours to
# release). ADR-0224 named the third state as the remaining slice: for the
# loser to *participate* — bind its own recorder and writer so its events land
# in its own capsule through the winner's single patch layer — and later
# release that binding, the token has to say which of the two it is.
#
# The prefix is internal. Callers still treat the token as opaque and still
# hand it straight back to uninstall_all(); wire_capture_state() decodes it.
_OWNER_PREFIX = "own:"
_PARTICIPANT_PREFIX = "par:"

#: Capture-scope binding handles by token — the owner's **and** every
#: participant's (ADR-0224 D3 ▸ Amendment 3) — so uninstall_all() can release a
#: binding from whatever context it is called in. Every entry is removed by the
#: uninstall that pairs with its install; the legacy ``uninstall_all()`` clears
#: them all. Capped so a caller that never hands its token back cannot grow it
#: without bound: past the cap a capture simply does not bind, and its marker
#: says so (``skipped-concurrent``) rather than claiming a scoped stream.
_scope_bindings: dict[str, str] = {}
_MAX_LIVE_SCOPES = 256

#: Tokens of the captures that the legacy unconditional ``uninstall_all()`` cut off
#: while they were still running: their wire stream has a gap, and
#: ``wire_capture_state`` must say so. Replaced on each such call, so bounded.
_truncated_participants: set[str] = set()

#: Owner tokens that were live while another capture tried to claim the hooks.
#:
#: This is the residual risk the single-owner guard does NOT remove. The hooks
#: are process-global monkeypatches holding the *owner's* writer, so while two
#: captures overlap, the non-owner's HTTP/file traffic is still intercepted and
#: recorded into the OWNER's capsule. The guard stops teardown and double-
#: recording; it cannot stop cross-attribution short of task-scoped hooks
#: (ADR-0224 phase 2).
#:
#: An evidence system must not leave that inferable only from a suspiciously
#: busy stream, so the owner can ask whether it was contended and mark its own
#: capsule accordingly.
_contended_owners: set[str] = set()


#: Opt-in strict mode (ADR-0224 OQ-2). Truthy values enable it.
STRICT_ENV_VAR = "NOVAFABRIC_CAPTURE_STRICT"


class ConcurrentCaptureRefused(RuntimeError):
    """Strict mode: a capture was refused because another is live in-process.

    Raised by :func:`install_all` **before** anything is installed or bound, so
    a refused capture leaves no state behind. It is the one deliberate exception
    to capture's fail-open rule: an operator who sets strict mode has asked that
    a knowingly partial or contended capsule be an error, not a silent
    degradation. Never raised unless strict mode was requested.
    """


def strict_capture_enabled(strict: bool | None = None) -> bool:
    """Explicit *strict* wins; otherwise ``NOVAFABRIC_CAPTURE_STRICT`` (default off)."""
    if strict is not None:
        return strict
    return os.environ.get(STRICT_ENV_VAR, "").strip().lower() in {"1", "true", "yes", "on"}


def _claim_hook_ownership(strict: bool = False) -> str:
    """Take a token for a new capture.

    With *strict*, raises :class:`ConcurrentCaptureRefused` when any capture is
    live, leaving no state.

    Returns an **owner** token (``own:``-prefixed) when no owner is live, or a
    **participant** token (``par:``-prefixed) otherwise. Both are non-empty and
    both must be handed back to :func:`uninstall_all`; the layer is removed when
    the last capture hands its token back.
    """
    global _hook_owner
    with _HOOK_OWNER_LOCK:
        busy = (
            _hook_owner is not None
            or bool(_lifecycle.live_captures())
            or any(t.startswith(_PARTICIPANT_PREFIX) for t in _scope_bindings)
        )
        if strict and busy:
            raise ConcurrentCaptureRefused(
                "another capture is live in this process and strict capture "
                f"({STRICT_ENV_VAR}) refuses to produce a concurrent, "
                "possibly partial capsule; run captures one at a time or "
                "unset strict mode (ADR-0224 OQ-2)"
            )
        if _hook_owner is None:
            _hook_owner = _OWNER_PREFIX + uuid.uuid4().hex
            if busy:
                _contended_owners.add(_hook_owner)
            return _hook_owner
        _contended_owners.add(_hook_owner)
        return _PARTICIPANT_PREFIX + uuid.uuid4().hex


def _release_hook_ownership(token: str) -> bool:
    """Give up ownership if *token* holds it. True if it did.

    Only an ``own:`` token that is still the live owner matches; an empty token,
    a participant token, or an owner token already released is a no-op here.
    """
    global _hook_owner
    with _HOOK_OWNER_LOCK:
        if (
            token
            and token.startswith(_OWNER_PREFIX)
            and _hook_owner is not None
            and _hook_owner == token
        ):
            _hook_owner = None
            return True
        return False


def _forget_contention(token: str) -> None:
    with _HOOK_OWNER_LOCK:
        _contended_owners.discard(token)


def current_hook_owner() -> str | None:
    """The live owner token, or None. Exposed for tests and diagnostics."""
    with _HOOK_OWNER_LOCK:
        return _hook_owner


def wire_capture_state(token: str, *, final: bool = False) -> str:
    """The honest ``metadata.wire_capture`` value for a capture holding *token*.

    - ``"installed"`` — every record counted for this capture is in its capsule and
      was raised in its scope, and nothing overlapped it.
    - ``"installed-contended"`` — another capture overlapped; nothing is missing.
    - ``"scoped-concurrent"`` — another capture was live when this one started;
      its events were filed into its own capsule through the shared patch layer.
    - ``"scoped-truncated"`` — the stream may have a gap, whether or not this
      capture overlapped another: a record was dropped, raised with no scope or
      after its capture ended, written through a thread scope that was only inherited
      while another run was live (discarded), or still on its way at release; a plugin was removed
      from the shared layer; or the legacy unconditional :func:`uninstall_all` cut
      it off.
    - ``"skipped-concurrent"`` — no wire-level hooks and no binding: the wire
      stream is absent, not empty (an empty token, or past the live-capture cap).

    A record raised where no capture's scope is (a thread no scope reached, or one
    whose capture has ended) is written nowhere and counted in
    ``capture-health.json`` of every capture that was live, under
    ``unattributed_events``. The ``nova capture`` child's capture covers its whole
    process and takes the records of threads that have no scope at all.

    Read this **before** :func:`uninstall_all`, which forgets the contention
    record so it cannot accumulate across a long-lived process. Pass ``final=True``
    when the answer goes into a capsule: the records of replies still unread are
    written first, and nothing more is then written to it, so the marker cannot be
    overtaken by a later record.
    """
    if not token:
        return "skipped-concurrent"
    capture = _lifecycle.get(token)
    if capture is not None and final:
        # A reply still unread is recorded now: after close() its record is refused.
        if not _locks.holding():
            with _lifecycle.ending_unread_replies():
                _end_open_reads([capture])
        capture.close()
        # The recorder writes to the capsule too: stop it with the writer.
        if capture.recorder and capture.owns_recorder and not capture.process_wide:
            capture.recorder.close()
    gap = capture is not None and (capture.has_gap or _fork_interrupted)
    with _HOOK_OWNER_LOCK:
        bound = token in _scope_bindings
        truncated = token in _truncated_participants
    if token.startswith(_PARTICIPANT_PREFIX):
        if truncated or (bound and gap):
            return "scoped-truncated"
        # Installed nothing and bound nothing: say absent, not scoped.
        return "scoped-concurrent" if bound else "skipped-concurrent"
    if gap or truncated:
        return "scoped-truncated"
    if owner_was_contended(token):
        return "installed-contended"
    return "installed"


def owner_was_contended(token: str) -> bool:
    """True if another capture overlapped *token*'s ownership.

    Callers should record this in their capsule: events raised where no single
    capture owned the context were recorded in neither.
    """
    with _HOOK_OWNER_LOCK:
        return bool(token) and token in _contended_owners


# Map of (target SDK module, hook module path, hook class name).
# Order is significant for the layering guard:
#   - Per-SDK hooks first (richer records than wire-level)
#   - Wire-level higher-layer before lower (requests > urllib3) so the
#     layering guard in _layering.py prevents double-recording
#   - Plugin discovery happens separately, after all built-ins
# A new hook is also named in capture/workload_hooks.py:HOOK_NAMES, or a capsule would
# refuse the report that lists it.
_BUILT_IN_HOOKS: tuple[tuple[str, str, str], ...] = (
    ("openai",     "novafabric.capture.hooks._openai",     "OpenAIHook"),
    ("anthropic",  "novafabric.capture.hooks._anthropic",  "AnthropicHook"),
    ("mcp",        "novafabric.capture.hooks._mcp",        "MCPHook"),
    # ADR-0306: the `record.tool` capture sink. Its "SDK" is NovaFabric's own
    # façade module, so it is always available and always installed.
    ("novafabric.capture.record", "novafabric.capture.hooks._python_tool", "PythonToolHook"),
    # ADR-0306 slice 3: the capture sink of the NovaFabric ADK tool plugin.
    # Installed when google-adk is importable; it imports nothing from ADK.
    ("google.adk", "novafabric.adapters._adk_tool_seam", "AdkToolHook"),
    # ADR-0306 slice 3: the capture sink of `wrap_tools` (OpenAI Agents SDK).
    # Installed when `agents` is importable; it imports nothing from it.
    ("agents", "novafabric.adapters._oai_tool_seam", "OaiToolHook"),
    # ADR-0306 slice 3: the capture sink of `langchain_tools.wrap_tools`.
    # Installed when langchain_core is importable; it imports nothing from it.
    ("langchain_core", "novafabric.adapters._langchain_tool_seam", "LangChainToolHook"),
    # ADR-0306 slice 3: the capture sink of `pydantic_ai.make_tool_capability`.
    # Installed when pydantic_ai is importable; it imports nothing from it.
    ("pydantic_ai", "novafabric.adapters._pydantic_ai_tool_seam", "PydanticAiToolHook"),
    ("requests",   "novafabric.capture.hooks._requests",   "RequestsHook"),
    ("httpx",      "novafabric.capture.hooks._httpx",      "HttpxHook"),
    # openai 3.x builds its default client on httpx2, not httpx; without this
    # an OpenAI call left no transport record and no network event. Optional:
    # installed only when httpx2 is importable (never a NovaFabric dependency).
    ("httpx2",     "novafabric.capture.hooks._httpx",      "Httpx2Hook"),
    ("aiohttp",    "novafabric.capture.hooks._aiohttp",    "AiohttpHook"),
    ("urllib3",    "novafabric.capture.hooks._urllib3",    "Urllib3Hook"),
    # Records a POST to a registry model host; a model call to any other host is
    # counted as dropped, so the capsule does not read as complete.
    ("urllib.request", "novafabric.capture.hooks._urllib", "UrllibHook"),
)

#: One method each hook patches: tells whether a library imported a second time
#: brought new classes or the ones patched already.
_PATCHED_METHOD: dict[str, tuple[str, str, str]] = {
    "openai": ("openai.resources.chat.completions", "Completions", "create"),
    "anthropic": ("anthropic.resources.messages", "Messages", "create"),
    "mcp": ("mcp.client.session", "ClientSession", "call_tool"),
    "requests": ("requests", "Session", "send"),
    "httpx": ("httpx", "Client", "send"),
    "httpx2": ("httpx2", "Client", "send"),
    "aiohttp": ("aiohttp", "ClientSession", "_request"),
    "urllib3": ("urllib3.connectionpool", "HTTPConnectionPool", "urlopen"),
    "urllib.request": ("urllib.request", "AbstractHTTPHandler", "do_open"),
}


def _is_sdk_available(sdk_module: str) -> bool:
    """Return True if ``sdk_module`` is importable WITHOUT importing it.

    Uses :func:`importlib.util.find_spec` to probe the import system
    for the module's spec without executing it.

    Originally introduced in v0.6.9 as a hot-path optimization with
    the hypothesis that find_spec would be substantially cheaper than
    full hook-module imports for absent SDKs. **The hypothesis was
    measured and disproven**: find_spec walks the same import-system
    machinery as a real import, so for the small hook modules in this
    package the saving is ~1.5 ms — within benchmark noise. See
    ``benchmarks/README.md`` for the methodology.

    The check is kept anyway because it makes intent explicit (check
    then import, vs try-then-recover) and avoids loading hook modules
    into ``sys.modules`` when they would no-op. Real subprocess-
    startup wins now require either a leaner novafabric package init
    chain or a sys.audit / sys.meta_path-based deferred install — both
    queued for v0.7.x architectural work.
    """
    try:
        return importlib.util.find_spec(sdk_module) is not None
    except (ImportError, ValueError):
        # ImportError: parent package is broken; ValueError: __spec__ is None.
        # Either way, the SDK isn't usable — treat as absent.
        return False


def _ensure_recorder(writer: "CapsuleWriter") -> None:
    """Set the module-level EventRecorder singleton from *writer* if unset.

    Wire-level hooks record NetworkEvent/FileEvent via
    ``get_current_recorder()`` rather than holding the writer directly, so the
    singleton must exist before any patched method can fire an event. This is
    essential wherever the hooks run in a different process or scope than the
    orchestrator that owns the recorder — the captured-workload subprocess
    (sitecustomize loader), the in-process SDK ``capture()`` wrapper, and the
    framework adapters. Without it the recorder is ``None`` in those contexts
    and all network/file events are silently dropped.

    Idempotent and fail-open: only sets the recorder when none exists (so an
    externally-owned recorder is never clobbered) and never lets a setup
    failure block hook installation.
    """
    global _recorder_set_by_install
    try:
        from novafabric.capture.event_recorder import (
            EventRecorder,
            get_process_recorder,
            set_current_recorder,
        )
        # The singleton, not the task-resolved recorder: a binding in the
        # calling task says nothing about what a bare thread will resolve, and
        # a stale one used to suppress the singleton entirely.
        if get_process_recorder() is None:
            _cap_dir = writer.capsule_dir
            _rec = EventRecorder(
                capsule_dir=_cap_dir,
                run_id=_cap_dir.name,
                capsule_id=_cap_dir.name,
                content_policy=getattr(writer, "content_policy", None),
            )
            set_current_recorder(_rec)
            _recorder_set_by_install = _rec
    except Exception:
        _log.debug("capture: could not set the recorder singleton", exc_info=True)


def _bind_scope(capture: _lifecycle.LiveCapture, *, own_recorder: bool) -> bool:
    """Bind *capture*'s scope — recorder and writer — to the calling task.

    Both kinds of capture bind (ADR-0224 D3 ▸ Amendment 3). A **participant**
    gets a fresh recorder on its own capsule; the owner binds the process
    recorder ``_ensure_recorder`` just settled, which may be one an outer owner
    of the process set.

    Returns True if a binding was made. Fail-open, like every other installation
    path: a capture that cannot bind degrades rather than failing the run it is
    observing, and ``wire_capture_state`` reports the degraded state honestly.
    """
    try:
        from novafabric.capture.event_recorder import (
            EventRecorder,
            bind_capture,
            get_process_recorder,
        )

        if own_recorder:
            cap_dir = capture.writer.capsule_dir
            capture.recorder = EventRecorder(
                capsule_dir=cap_dir, run_id=cap_dir.name, capsule_id=cap_dir.name,
                content_policy=getattr(capture.writer, "content_policy", None),
            )
            capture.owns_recorder = True
        else:
            capture.recorder = get_process_recorder()
            capture.owns_recorder = capture.recorder is _recorder_set_by_install
        if capture.recorder is not None:
            capture.drops_before = sum(capture.recorder.drop_counts.values())
        handle = bind_capture(recorder=capture.recorder, writer=capture.sink)
        with _HOOK_OWNER_LOCK:
            _scope_bindings[capture.token] = handle
        return True
    except Exception:
        _log.debug("capture: could not bind a capture scope", exc_info=True)
        return False


def _release_scope(token: str) -> bool:
    """Release *token*'s capture scope from any context. True if one was live."""
    with _HOOK_OWNER_LOCK:
        handle = _scope_bindings.pop(token, None)
    if handle is None:
        return False
    try:
        from novafabric.capture.event_recorder import unbind_capture

        unbind_capture(handle)
    except Exception:
        _log.debug("capture: could not release a capture scope", exc_info=True)
    return True


def detach_capture_scope(token: str) -> object | None:
    """Unbind *token*'s scope from the calling context, keeping the capture live.

    From then on only what runs inside its scope is its own. Returns the
    scope for :func:`novafabric.capture.event_recorder.entered_scope`, or None
    when *token* binds nothing. Fail-open: a stream that cannot be detached
    keeps the previous behaviour.
    """
    with _HOOK_OWNER_LOCK:
        handle = _scope_bindings.get(token)
    if handle is None:
        return None
    try:
        from novafabric.capture.event_recorder import detach_capture

        return detach_capture(handle)
    except Exception:
        _log.debug("capture: could not detach a capture scope", exc_info=True)
        return None


def enter_capture_scope(token: str) -> None:
    """Make *token*'s scope the calling context's, before a call known to be its own."""
    with _HOOK_OWNER_LOCK:
        handle = _scope_bindings.get(token)
    if handle is None:
        return
    try:
        from novafabric.capture.event_recorder import enter_capture

        enter_capture(handle)
    except Exception:
        _log.debug("capture: could not enter a capture scope", exc_info=True)


def _release_every_scope() -> int:
    """Process reset: revoke every capture binding, in every context."""
    with _HOOK_OWNER_LOCK:
        _scope_bindings.clear()
    try:
        from novafabric.capture.event_recorder import unbind_all_captures

        return unbind_all_captures()
    except Exception:
        _log.debug("capture: could not release capture scopes", exc_info=True)
        return 0


def _install_plugins(parent_span_id: str) -> None:
    """Discover and install third-party hook plugins (entry-point group).

    Plugins discovered via the 'novafabric.hooks' entry-point group (RFC-0001
    §Detailed design — Option C, sub-track C-2). Each plugin is isolated: a
    buggy plugin must not break built-in capture. Plugin discovery is NOT
    skipped based on SDK availability — plugin authors opt in via the entry
    point and may have their own dependency-presence checks. Each gets its own
    writer, so that one holding a capsule's path can be told apart.
    """
    from novafabric.capture.hooks._plugin import (
        discover_plugin_hooks,
        install_discovered_plugins,
    )
    from novafabric.capture.workload_hooks import PLUGIN

    for found in discover_plugin_hooks():
        writer = _lifecycle.LayerWriter()
        installed = install_discovered_plugins(
            writer=writer,  # type: ignore[arg-type]
            parent_span_id=parent_span_id,
            discovered=[found],
        )
        if not installed:  # logged there; the captures of this layer lack its records
            _failed_hooks.add(PLUGIN)
        for hook in installed:
            _installed.append(hook)
            _plugin_writers.append((hook, writer))


def _remove_plugins_holding_a_path() -> None:
    """Called as the layer starts to serve a further capture.

    A plugin that asked for a capsule's path may write there for any later call, from
    any capture and after that capsule is sealed, so it is taken off the layer.
    """
    global _layer_incomplete
    for entry in [e for e in _plugin_writers if e[1].holds_a_path]:
        hook = entry[0]
        try:
            hook.uninstall()  # type: ignore[attr-defined]
        except Exception as exc:
            _log.warning("capture: a plugin did not uninstall (%s)", type(exc).__name__)
        _plugin_writers.remove(entry)
        if hook in _installed:
            _installed.remove(hook)
        _layer_incomplete = True
        _log.warning(
            "capture: removed a plugin that holds one capsule's path, because a second "
            "capture started; both capsules are marked scoped-truncated"
        )
    if _layer_incomplete:
        for capture in _lifecycle.live_captures():
            capture.gap = True


def _after_fork_in_child() -> None:
    """Only the forking thread exists in the child: replace the locks others may hold.

    If another thread was half way through installing or removing the layer, take what
    there is of it down; the child's next capture installs it whole, and every capture
    in this process says its stream may have a gap.
    """
    global _LAYER_LOCK, _HOOK_OWNER_LOCK, _fork_interrupted, _layer_changer
    _HOOK_OWNER_LOCK = CaptureLock()
    _LAYER_LOCK = CaptureLock()
    try:
        from novafabric.capture import event_recorder
        from novafabric.capture.hooks import _threads

        event_recorder.reinit_locks_after_fork()
        _lifecycle.reinit_locks_after_fork()
        _threads.reinit_lock_after_fork()
        _locks.reset_after_fork()
        if _layer_changer is not None and _layer_changer != threading.get_ident():
            _fork_interrupted = True
            _layer_changer = None
            _remove_layer()
    except Exception:
        _log.warning("capture: could not reset capture state after fork", exc_info=True)


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


def install_all(
    writer: "CapsuleWriter",
    parent_span_id: str,
    *,
    strict: bool | None = None,
    process_wide: bool = False,
) -> str:
    """Start a capture: install the hooks if no capture has, and bind this one.

    Returns an opaque **token**: an owner token when no other capture is live, or
    a participant token otherwise (nothing is installed, but this capture's own
    recorder and writer are bound to the calling task — ADR-0224 D3). Pass it to
    :func:`wire_capture_state` for the honest ``wire_capture`` marker, then
    straight back to :func:`uninstall_all`. Past the live-capture cap the capture is not registered:
    its token reads ``skipped-concurrent`` and it records nothing through the hooks.

    Hooks for absent SDKs are skipped entirely — the hook module is
    not even imported. The performance impact is small (see
    :func:`_is_sdk_available`); the main benefit is making intent
    explicit at the install-orchestration layer.

    ``strict`` (default: the ``NOVAFABRIC_CAPTURE_STRICT`` env var, else off)
    makes an overlapping capture raise :class:`ConcurrentCaptureRefused` before
    anything is installed. Off, behaviour is unchanged.

    ``process_wide`` declares that this capture covers the whole process (the
    ``nova capture`` child), so it takes the records no narrower scope claims.

    Sets the EventRecorder singleton (see :func:`_ensure_recorder`) so the
    wire-level hooks can write their event streams.

    This is the **eager** path: present SDKs are imported now in order to be
    patched. For the import-deferred path that avoids importing unused SDKs at
    startup, see :func:`install_all_deferred` (``--fast-emit``).
    """
    global _layer_span_id
    with _LAYER_LOCK.within(_INSTALL_WAIT_S) as held:
        if not held:
            # Fail open: the framework call goes on uncaptured, unless that was refused.
            if strict_capture_enabled(strict):
                raise ConcurrentCaptureRefused(
                    "the capture layer was busy and strict capture mode is set, so this "
                    "run is refused rather than left uncaptured"
                )
            _log.warning("capture: the capture layer was busy; this run is not captured")
            return ""
        # Strict mode (opt-in, default off — ADR-0224 OQ-2): refuse a capture
        # that would overlap another, instead of degrading to a scoped capsule.
        strict = strict_capture_enabled(strict)
        token = _claim_hook_ownership(strict)
        capture = _lifecycle.LiveCapture(
            token, writer, parent_span_id, layer_span_id="", process_wide=process_wide,
        )
        if not _lifecycle.register(capture, limit=_MAX_LIVE_SCOPES):
            _release_hook_ownership(token)
            _forget_contention(token)
            _log.warning(
                "capture: %d captures are live; not adding another — "
                "a caller is not handing its install_all() token back",
                _MAX_LIVE_SCOPES,
            )
            return _PARTICIPANT_PREFIX + uuid.uuid4().hex
        # Decided only now: a registered capture keeps the layer up, whereas before
        # this a release run by the collector could still have removed it.
        first_layer = not (_installed or _deferred_layer)
        if first_layer:
            _layer_span_id = parent_span_id
        capture.layer_span_id = _layer_span_id
        try:
            owner = token.startswith(_OWNER_PREFIX)
            if owner:
                _ensure_recorder(writer)
            _bind_scope(capture, own_recorder=not owner)
            if first_layer:
                _install_layer(parent_span_id)
            else:
                _install_thread_propagation()
                _remove_plugins_holding_a_path()
            for sdk_module in sorted(_failed_hooks):
                _note_unpatched(sdk_module, capture)
        except BaseException:
            uninstall_all(token)
            raise
    return token


def _install_layer(parent_span_id: str) -> None:
    global _layer_changer
    _layer_changer = threading.get_ident()
    try:
        _install_hooks(parent_span_id)
    finally:
        _layer_changer = None


def _install_hooks(parent_span_id: str) -> None:
    writer: "CapsuleWriter" = _lifecycle.LayerWriter()  # type: ignore[assignment]
    for sdk_module, hook_module_path, hook_class_name in _BUILT_IN_HOOKS:
        # Installing imports the SDK, and a library can raise anything on import.
        try:
            if not _is_sdk_available(sdk_module):
                continue
            hook_module = importlib.import_module(hook_module_path)
            hook_cls = getattr(hook_module, hook_class_name)
            _install_listed(hook_cls(writer=writer, parent_span_id=parent_span_id))
            if _left_unpatched(sdk_module):
                _failed_hooks.add(sdk_module)
                _warn_hook_failed(sdk_module, SdkNotPatched(sdk_module))
        except ConcurrentCaptureRefused:
            raise
        except Exception as exc:  # noqa: BLE001 -- only this library's recording is lost
            if _is_own_configuration_error(exc):
                raise
            _failed_hooks.add(sdk_module)
            _warn_hook_failed(sdk_module, exc)

    _install_thread_propagation()
    _install_plugins(parent_span_id)


def _is_own_configuration_error(exc: Exception) -> bool:
    """A URL registry file the operator chose and that cannot be read.

    Not a library's fault, and every wire hook would be lost to it, so it is raised
    with its path and reason.
    """
    registry = sys.modules.get("novafabric.capture.hooks._url_registry")
    return registry is not None and isinstance(exc, registry.UrlRegistryError)


def _warn_hook_failed(sdk_module: str, exc: Exception) -> None:
    """Say, once per SDK, that its hook did not install. The type only, not the message."""
    if sdk_module not in _warned_hooks:
        _warned_hooks.add(sdk_module)
        _log.warning(
            "capture: the %s hook did not install (%s); the workload continues and "
            "what that hook records is missing from the capsule",
            sdk_module, type(exc).__name__,
        )
    _log.debug("capture: the %s hook did not install", sdk_module, exc_info=True)


#: Per SDK a hook waits for: the capture whose record is missing if it is never patched.
_waiting_hooks: dict[str, _lifecycle.LiveCapture] = {}


def _can_watch_imports() -> bool:
    """Whether hooks can wait for their SDK here; if not, every SDK is imported now."""
    from novafabric.capture.hooks._import_watch import can_watch

    return can_watch()


def _install_on_import(
    sdk_module: str, make: Callable[[], Any], capture: _lifecycle.LiveCapture
) -> None:
    """Install one hook when the workload imports *sdk_module*; now, if it has.

    The hook is used up only when :func:`_is_patched` says so. Several hooks install
    nothing, and raise nothing, on an SDK that is not (fully) there: such a hook is
    taken off again and a new one tried later. What is still not patched when the
    process ends, or was used before it was, is a gap in ``capture-health.json``
    (:func:`note_unpatched_sdks`).
    """
    from novafabric.capture.hooks._import_watch import register_post_import_hook

    def on_import(_module: object) -> bool:
        if not _deferred_layer:
            return True  # the layer was taken down before the SDK was imported
        if checked and _is_patched(sdk_module):
            return True  # imported again around the same classes: a second patch records twice
        hook = None
        try:
            hook = make()
            _install_listed(hook)
            if not checked or _is_patched(sdk_module):
                return True
            _installed.remove(hook)
        except Exception as exc:  # noqa: BLE001 -- the workload's import goes on
            _log.debug("capture: the %s hook did not install", sdk_module, exc_info=True)
            # A checked SDK left unpatched is counted later (note_unpatched_sdks).
            if not checked:
                _note_unpatched(sdk_module, capture, exc)
        if hook is not None:
            hook.uninstall()  # it may have patched a part
        return False

    #: Whether there is a method to check. The other hooks patch nothing when installed.
    checked = sdk_module in _PATCHED_METHOD
    if not checked:
        register_post_import_hook(sdk_module, on_import)
        return
    _waiting_hooks[sdk_module] = capture
    register_post_import_hook(
        sdk_module, on_import, once=False, late=lambda: _note_unpatched(sdk_module, capture)
    )


class SdkNotPatched(RuntimeError):
    """An SDK was in use without its capture hook."""


def _note_unpatched(
    sdk_module: str, capture: _lifecycle.LiveCapture, error: Exception | None = None
) -> None:
    """Count one record lost because *sdk_module* has no hook; *error* says why."""
    from novafabric.capture.hooks._fail_open import (
        MODEL_CALLS_STREAM,
        TOOL_CALLS_STREAM,
        note_capture_failure,
    )

    capture.gap = True
    _ensure_recorder(capture.writer)  # with --fast-emit the first hook makes it
    _adopt_recorder(capture)
    from novafabric.capture.workload_hooks import PLUGIN

    # The hooks with no method to check are the tool-call sinks. What a plugin records is
    # not known: its loss is counted once, as a model call.
    tools = sdk_module == "mcp" or sdk_module not in (*_PATCHED_METHOD, PLUGIN)
    stream = TOOL_CALLS_STREAM if tools else MODEL_CALLS_STREAM
    note_capture_failure(sdk_module, stream, error or SdkNotPatched(sdk_module))


def note_unpatched_sdks() -> None:
    """Count a lost record for each SDK the workload loaded that is not patched.

    A module of the workload's own that only has the name of an SDK does not count.

    Called when the captured process ends, before its losses are handed over. How many
    calls were made is not known, so it is one per SDK. Never raises.
    """
    from novafabric.capture.hooks._import_watch import loaded_module

    if not _deferred_layer:
        return
    for sdk_module, capture in tuple(_waiting_hooks.items()):
        try:
            module = loaded_module(sdk_module)
            if module is None or _is_patched(sdk_module):
                continue
            if _is_the_sdk(sdk_module, module):
                _note_unpatched(sdk_module, capture)
        except Exception:  # noqa: BLE001 -- runs at the exit of the user's workload
            _log.debug("capture: could not check the %s hook", sdk_module, exc_info=True)


def _is_the_sdk(sdk_module: str, module: ModuleType) -> bool:
    """Whether *module* is the SDK, not the workload's own module or stand-in of that name.

    It has the class the hook patches, or, for an SDK that moved that class, its file is
    in the installed distribution.
    """
    where, class_name, _method = _PATCHED_METHOD[sdk_module]
    if isinstance(getattr(sys.modules.get(where), class_name, None), type):
        return True
    return _in_distribution(sdk_module, getattr(module, "__file__", None))


def _in_distribution(sdk_module: str, file: object) -> bool:
    """Whether *file* is in the installed distribution of *sdk_module*."""
    import importlib.metadata  # only here: it is slow to import, at every start
    from pathlib import Path

    if not isinstance(file, str):
        return False
    top = sdk_module.partition(".")[0]
    try:
        installed = Path(str(importlib.metadata.distribution(top).locate_file(top)))
    except importlib.metadata.PackageNotFoundError:
        return False
    return Path(file).resolve().is_relative_to(installed.resolve())


def _left_unpatched(sdk_module: str) -> bool:
    """Whether the hook just installed for *sdk_module* patched nothing of the real SDK.

    A hook catches the ImportError of its own SDK and returns, so nothing is raised. A
    module of the workload's own that only has the name does not count.
    """
    if sdk_module not in _PATCHED_METHOD or _is_patched(sdk_module):
        return False
    module = sys.modules.get(sdk_module)
    if module is not None:
        return _is_the_sdk(sdk_module, module)
    try:  # its import failed, so only its spec says where it is
        spec = importlib.util.find_spec(sdk_module)
    except (ImportError, ValueError):
        return False
    return spec is not None and _in_distribution(sdk_module, spec.origin)


def _is_patched(sdk_module: str) -> bool:
    """Whether the classes *sdk_module* has now are ones a hook already patched."""
    where, class_name, method = _PATCHED_METHOD[sdk_module]
    function = getattr(getattr(sys.modules.get(where), class_name, None), method, None)
    for _ in range(32):  # another tool may have wrapped the method after us
        if function is None:
            return False
        if str(getattr(function, "__globals__", {}).get("__name__", "")).startswith(__name__):
            return True
        function = getattr(function, "__wrapped__", None)
    return False


def active_hooks() -> list[str]:
    """The hooks in place in this process now, by the names of ``capture/workload_hooks.py``.

    A hook that patches an SDK counts only when the SDK's method is really patched: some
    install nothing, and raise nothing, on a version they do not know. The others are
    sinks that serve a call made to them, so being installed is all there is to check.
    """
    from novafabric.capture.workload_hooks import PLUGIN

    installed = {(type(h).__module__, type(h).__name__) for h in tuple(_installed)}
    names = [
        sdk for sdk, module, cls in _BUILT_IN_HOOKS
        if (module, cls) in installed and (sdk not in _PATCHED_METHOD or _is_patched(sdk))
    ]
    return [*names, PLUGIN] if _plugin_writers else names


def _install_listed(hook: Any) -> None:
    """Install *hook*, listed first: a child forked half way can then take it off.

    A hook that raises is uninstalled, so that nothing it patched before stays.
    """
    _installed.append(hook)
    try:
        hook.install()
    except BaseException:
        try:
            hook.uninstall()
        except Exception as exc:  # noqa: BLE001 -- the install's own error is raised
            _log.warning(
                "capture: a half-installed hook did not uninstall (%s)", type(exc).__name__
            )
        finally:
            _installed.remove(hook)
        raise


def _install_thread_propagation() -> None:
    """Carry capture scopes into threads and pool items (ADR-0224 D3 ▸ Am. 4).

    Part of the patch layer, so it lives and dies with it. Fail-open: a failure
    here leaves threads unbound.
    """
    try:
        from novafabric.capture.hooks._threads import ThreadContextHook

        if any(isinstance(h, ThreadContextHook) for h in _installed):
            return
        _install_listed(ThreadContextHook())
    except Exception:
        _log.debug("capture: thread scope propagation not installed", exc_info=True)


#: What ``CapsuleWriter.open()`` creates and nothing else has touched yet.
_FRESH_CAPSULE_ENTRIES = frozenset(
    {"inputs", "outputs", "model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"}
)


def _discard_unwritten_capsule(writer: "CapsuleWriter") -> None:
    """Remove a capsule directory that was opened but never written to.

    Only the exact skeleton ``CapsuleWriter.open()`` creates, with every file
    empty, is removed — anything else is left alone (capsules are append-only;
    this undoes our own just-made, empty directory, never evidence).
    """
    import shutil

    try:
        d = writer.capsule_dir
        entries = {p.name: p for p in d.iterdir()}
        if not set(entries) <= _FRESH_CAPSULE_ENTRIES:
            return
        for p in entries.values():
            if p.is_dir():
                if any(p.iterdir()):
                    return
            elif p.stat().st_size:
                return
        shutil.rmtree(d)
        writer.release_lock()
    except Exception:  # noqa: BLE001 — cleanup must not mask the refusal
        _log.debug("capture: could not discard the refused capsule", exc_info=True)


def install_all_or_discard(
    writer: "CapsuleWriter", parent_span_id: str, *, strict: bool | None = None
) -> str:
    """:func:`install_all` for adapters that have already opened *writer*.

    Identical, except that a strict-mode :class:`ConcurrentCaptureRefused` also
    removes the empty capsule directory the caller just opened, so a refused
    capture leaves no trace on disk (as well as no hook state — the refusal is
    raised before anything is installed). The refusal is re-raised unchanged.
    """
    try:
        if strict is None:
            return install_all(writer=writer, parent_span_id=parent_span_id)
        return install_all(writer=writer, parent_span_id=parent_span_id, strict=strict)
    except ConcurrentCaptureRefused:
        _discard_unwritten_capsule(writer)
        raise


def install_all_deferred(
    writer: "CapsuleWriter", parent_span_id: str, *, process_wide: bool = True
) -> None:
    """Install built-in hooks *lazily*, triggered by the workload's own imports.

    Unlike :func:`install_all`, this does **not** import any target SDK at
    startup. For each built-in hook it registers a post-import callback
    (see :mod:`novafabric.capture.hooks._import_watch`) that
    fires only if/when the workload imports that SDK — at which point the SDK
    is already loaded (the workload's own cost) and patching adds ~nothing.

    This eliminates "startup cost #2" — the ~700 ms (openai) / ~340 ms (mcp)
    paid at interpreter startup by the eager path to import SDKs purely to patch
    them, even when the workload never calls them. It is the lazy-import path of
    the warm-capture-daemon design (ADR-0092 slice B).

    Fidelity is preserved: when a hook *does* install (its SDK is imported), it
    is the identical hook class, and the EventRecorder singleton is set lazily
    in the callback before the patched method can fire an event. SDKs already
    imported when this runs are patched immediately (handled by
    :func:`~novafabric.capture.hooks._import_watch.register_post_import_hook`).
    Plugin discovery still runs eagerly (small, opt-in, no uniform target SDK
    to gate on).

    It registers as a live capture and holds the layer like :func:`install_all`,
    so a capture started later in the process shares it instead of stacking a
    second one. It returns no token: it lasts as long as the process.
    """
    global _deferred_layer, _layer_span_id
    with _LAYER_LOCK.within(_INSTALL_WAIT_S) as held:
        if not held:
            _log.warning("capture: the capture layer was busy; this run is not captured")
            return
        token = _claim_hook_ownership()
        capture = _lifecycle.LiveCapture(
            token, writer, parent_span_id, layer_span_id="", process_wide=process_wide,
        )
        if not _lifecycle.register(capture, limit=_MAX_LIVE_SCOPES):
            _release_hook_ownership(token)
            return
        first_layer = not (_installed or _deferred_layer)
        if first_layer:
            _layer_span_id = parent_span_id
        capture.layer_span_id = _layer_span_id
        if not first_layer:
            _ensure_recorder(writer)
            _bind_scope(capture, own_recorder=not token.startswith(_OWNER_PREFIX))
            _remove_plugins_holding_a_path()
            return
        _deferred_layer = True
    layer_writer: "CapsuleWriter" = _lifecycle.LayerWriter()  # type: ignore[assignment]

    def _make(hook_module_path: str, hook_class_name: str) -> Any:
        # Recorder must exist before the patched method can fire an event.
        _ensure_recorder(writer)
        _adopt_recorder(capture)
        hook_cls = getattr(importlib.import_module(hook_module_path), hook_class_name)
        return hook_cls(writer=layer_writer, parent_span_id=parent_span_id)

    can_watch = _can_watch_imports()
    for sdk_module, hook_module_path, hook_class_name in _BUILT_IN_HOOKS:
        make = functools.partial(_make, hook_module_path, hook_class_name)
        if can_watch:
            _install_on_import(sdk_module, make, capture)
        else:
            try:
                if _is_sdk_available(sdk_module):
                    _install_listed(make())
                    if _left_unpatched(sdk_module):
                        _note_unpatched(sdk_module, capture)
            except Exception as exc:  # noqa: BLE001 -- the workload goes on without this hook
                _note_unpatched(sdk_module, capture, exc)

    _install_plugins(parent_span_id)
    from novafabric.capture.workload_hooks import PLUGIN

    if PLUGIN in _failed_hooks:
        _note_unpatched(PLUGIN, capture)


def _adopt_recorder(capture: _lifecycle.LiveCapture) -> None:
    """Give a capture that bound nothing the process recorder, once there is one."""
    from novafabric.capture.event_recorder import get_process_recorder

    if capture.recorder is None:
        capture.recorder = get_process_recorder()
        capture.owns_recorder = capture.recorder is _recorder_set_by_install


def uninstall_all(token: str | None = None) -> bool:
    """End a capture. Returns True if the patch layer was removed by this call.

    ``token`` is what :func:`install_all` returned. That capture's scope,
    writer and recorder are released — from whatever context this runs in — and
    the layer is removed only when no capture is left. A token already handed
    back, or unknown, does nothing.

    ``token=None`` keeps the historical unconditional behaviour, which releases
    every capture and removes the layer. It is correct **only** where exactly
    one capture exists per process. Every in-process caller (SDK wrapper,
    framework adapters) must pass its token.

    It never waits for ever (capture/_locks.py). Called by a thread that already
    holds a capture lock -- a finaliser, whoever wrote it -- or unable to get the
    layer lock in time, it hands the release on and returns False.
    """
    if _locks.holding():
        _locks.defer(uninstall_all, token)
        return False
    # Close the capsules first, outside the layer lock: closing waits for a record being
    # written, and the collector can run another release on the writing thread, which
    # then needs the layer lock.
    if token is None:
        closing = _lifecycle.live_captures()
    else:
        capture = _lifecycle.get(token)
        closing = [] if capture is None else [capture]
    _end_open_reads(closing)
    for capture in closing:
        _close_capture(capture)
    with _LAYER_LOCK as held:
        if not held:
            # The capsules above are closed; only taking the patches off is left. The
            # scopes go now: the caller's own calls belong to the capture around this one.
            for capture in closing:
                _release_scope(capture.token)
            for later in [token] if token is not None else [c.token for c in closing]:
                _locks.defer(uninstall_all, later)
            return False
        if token is None:
            captures = _lifecycle.live_captures()
            cut_off = {c.token for c in captures}
            for capture in captures:
                _retire(capture.token)
            _release_hook_ownership(current_hook_owner() or "")
            _release_every_scope()
            _lifecycle.reset()
            with _HOOK_OWNER_LOCK:
                _truncated_participants.clear()
                _truncated_participants.update(cut_off)
            _remove_layer()
            return True
        if not token:
            return False
        was_owner = _release_hook_ownership(token)
        if was_owner:
            # Bounded: the contention record exists so the owner can mark its own
            # capsule, and that read has happened by now (see wire_capture_state).
            _forget_contention(token)
        if not (_retire(token) or was_owner):
            return False
        if _lifecycle.live_captures():
            return False
        _remove_layer()
        return True


def _end_open_reads(closing: list[_lifecycle.LiveCapture]) -> None:
    """Write the records of the responses still unread, while their capsules take them."""
    streams = sys.modules.get("novafabric.capture.hooks._sdk_streams")
    if streams is None or not closing:  # not imported: no hook has a read open
        return
    try:
        streams.end_open_reads(closing)
    except Exception as exc:  # noqa: BLE001 -- a release never fails the workload
        _log.warning("capture: could not record the unread responses (%s)", type(exc).__name__)


def _close_capture(capture: _lifecycle.LiveCapture) -> None:
    """Stop writing one capture's capsule and write its capture-health report."""
    capture.close()
    recorder = capture.recorder
    if recorder is None or not capture.owns_recorder:
        return
    try:
        # A whole-process capture's losses are merged by the orchestrator.
        if not capture.process_wide:
            if unwritten := recorder.finalize_health():
                capture.writer.health_unwritten = unwritten
    except Exception:
        _log.warning("capture: could not write capture-health.json", exc_info=True)
    recorder.close()


def _retire(token: str) -> bool:
    """Forget one capture: after this returns, nothing more is written to its capsule."""
    global _recorder_set_by_install
    capture = _lifecycle.remove(token)
    if capture is None:
        _release_scope(token)
        return False
    if capture.live:  # registered after uninstall_all() closed the ones it knew of
        _close_capture(capture)
    _release_scope(token)
    recorder = capture.recorder
    if recorder is not None and capture.owns_recorder and recorder is _recorder_set_by_install:
        try:
            from novafabric.capture.event_recorder import clear_current_recorder

            clear_current_recorder(recorder)
        finally:
            _recorder_set_by_install = None
    return True


def _remove_layer() -> None:
    global _recorder_set_by_install, _deferred_layer, _layer_changer, _layer_incomplete
    _layer_changer = threading.get_ident()
    _deferred_layer = False
    _layer_incomplete = False
    _failed_hooks.clear()
    _plugin_writers.clear()
    for hook in _installed:
        try:
            hook.uninstall()  # type: ignore[attr-defined]
        except Exception as exc:
            _log.warning("capture: a hook did not uninstall (%s)", type(exc).__name__)
    _installed.clear()
    _lifecycle.discard_private_directory()  # no plugin holds it any more
    _layer_changer = None
    # Clear the recorder only if install_all() set it (in-process SDK / adapter
    # paths). When an orchestrator owns the recorder it clears its own.
    if _recorder_set_by_install is not None:
        try:
            from novafabric.capture.event_recorder import clear_current_recorder
            clear_current_recorder(_recorder_set_by_install)  # type: ignore[arg-type]
        except Exception:
            _log.debug("capture: could not clear the recorder", exc_info=True)
        finally:
            _recorder_set_by_install = None
