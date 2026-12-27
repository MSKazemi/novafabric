"""Tool policy for replay: ``replay.yaml`` ``tool_overrides`` and the safety ladder.

One implementation, used twice (ADR-0306 D8, slice 2):

* the engine resolves ``replay.yaml`` into a per-tool override table and hands it
  to the replayed process (``TOOL_POLICY_ENV``), where ``MockToolDispatcher``
  applies :func:`decide_intercepted` to every intercepted call;
* ``--dry-run`` renders :meth:`PolicyEvaluator.check_tool`, which calls the same
  :func:`decide_intercepted` for every recorded call.

Trust is asymmetric because ``replay.yaml`` ships inside the capsule (ADR-0306
fact 9, owner decision 2026-10-09 "Strict"): a **restriction** it states
(``allow: false``) always holds, even under ``--permissive``; a **permission**
(``allow: true``) takes effect only when the operator also passes the ladder flag
for the tool's mutation class. The class that gates an MCP call is always
``unknown`` -- the class a capsule records is never used to grant anything.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric._oneline import visible
from novafabric.replay._contract import (
    NO_COVERAGE,
    TOOL_SURFACE_MCP,
    NestedCoverage,
    is_not_served_tool_record,
    is_observed_tool_record,
    nested_coverage,
    not_servable_reason,
    serves_on_match,
    tool_surface,
)
from novafabric.replay._flags import ReplayFlags, ladder_flag

#: Env var naming the JSON override table the replayed process enforces.
TOOL_POLICY_ENV = "NOVAFABRIC_REPLAY_TOOL_POLICY_PATH"

#: Env var set to ``1`` when the replayed process MUST install its dispatchers
#: even under ``--permissive``: an ``allow: false`` override cannot hold if the
#: tool dispatcher is missing, so a failed install stops the process.
INSTALL_REQUIRED_ENV = "NOVAFABRIC_REPLAY_INSTALL_REQUIRED"

#: Set for a replay that sends no model request it has no answer for although its
#: divergence policy is ``warn`` (an intervention without ``--permissive``).
LIVE_MODEL_CALLS_ENV = "NOVAFABRIC_REPLAY_LIVE_MODEL_CALLS"
LIVE_MODEL_CALLS_REFUSE = "refuse"

#: Set to ``1`` for a replay whose sandbox lets no send out (``--hermetic`` on the
#: Landlock backend): a model call ``--permissive`` lets through is then blocked, not
#: live. Never set for bubblewrap, where a server inside the sandbox or a Unix socket
#: on a visible path can still answer.
SENDS_BLOCKED_ENV = "NOVAFABRIC_REPLAY_SENDS_BLOCKED"

#: What a dispatcher does with one intercepted call.
ToolAction = Literal["serve", "live", "refuse"]


@dataclass(frozen=True)
class ToolOverride:
    """One ``replay.yaml`` ``tool_overrides`` entry, normalised."""

    tool_name: str
    allow: bool
    rationale: str | None = None

    @property
    def label(self) -> str:
        return f"tool_override allow={'true' if self.allow else 'false'}"


#: Longest tool name a refusal quotes (the name is capsule data).
_MAX_NAME_IN_ERROR = 120


class ReplayPolicyMalformedError(CapsuleRequiredFileError):
    """``replay.yaml`` ``tool_overrides`` holds an entry replay cannot read.

    A :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`, so ``nova``
    prints one ``error:`` line and exits 2 (the root group's rule). Nothing from
    the file is loaded: an unreadable entry may be an ``allow: false`` the author
    meant, and dropping it would let the tool run live (fail-open). The message
    names the entry and its tool, never the offending value.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"replay.yaml is present but cannot be used: {reason}. No override from it "
            "was loaded, because a dropped allow: false would let the tool run live; "
            "fix the entry (allow must be true or false) or remove it, then try again.",
            rel="replay.yaml",
            reason=reason,
        )


def _entry_label(index: int, name: str) -> str:
    shown = name if len(name) <= _MAX_NAME_IN_ERROR else name[:_MAX_NAME_IN_ERROR] + "…"
    return f"tool_overrides[{index}] (tool {shown!r})"


def load_tool_overrides(replay_policy: dict[str, Any]) -> dict[str, ToolOverride]:
    """``tool_name`` -> override. The schema shape is ``{tool_name, allow: bool}``;
    the legacy ``action: replay|refuse`` shape is still read (a boolean ``allow``
    wins over it). An entry with neither (``allow`` and ``action`` unset, null or
    an empty ``action``) states no decision and denies nothing, so it is ignored.

    Fails closed on an ``allow`` that is set but is not a boolean (``"false"``,
    ``0``, ``"no"``) and, with no boolean ``allow``, on an ``action`` other than
    ``replay`` / ``refuse`` (``mock``, ``deny``, ``false``):
    :class:`ReplayPolicyMalformedError` names the entry and its tool, never the
    value, and nothing from the file is loaded. Ignoring either used to drop a
    deny the author may have meant, so the tool could run live. ``allow: null``
    counts as unset. The same refusal covers a ``tool_overrides`` that is not a
    list (a mapping used to be iterated by its keys and every deny in it dropped)
    and an entry that states a decision but names no tool.

    A tool named twice keeps its deny: ``allow: false`` always holds, so a later
    ``allow: true`` for the same tool never lifts an earlier restriction.
    """
    raw = replay_policy.get("tool_overrides")
    if not raw:
        return {}
    if not isinstance(raw, list):
        raise ReplayPolicyMalformedError(
            f"tool_overrides is not a list (got {type(raw).__name__})"
        )
    out: dict[str, ToolOverride] = {}
    for index, override in enumerate(raw):
        if not isinstance(override, dict):
            continue
        name = override.get("tool_name", "")
        allow = override.get("allow")
        action = override.get("action", "")
        if not isinstance(name, str) or not name:
            if allow is not None or (action is not None and action != ""):
                raise ReplayPolicyMalformedError(
                    f"tool_overrides[{index}] states a decision but has no tool_name "
                    "string"
                )
            continue
        rationale = override.get("rationale")
        rationale = str(rationale) if rationale else None
        if isinstance(allow, bool):
            decided = ToolOverride(name, allow, rationale)
        elif allow is not None:
            raise ReplayPolicyMalformedError(
                f"{_entry_label(index, name)}: allow is not a boolean "
                f"(got {type(allow).__name__})"
            )
        elif action in ("replay", "refuse"):
            decided = ToolOverride(name, action == "replay", rationale)
        elif action is not None and action != "":
            raise ReplayPolicyMalformedError(
                f"{_entry_label(index, name)}: action is neither replay nor refuse "
                f"(a {type(action).__name__})"
            )
        else:
            continue
        previous = out.get(name)
        if previous is not None and not previous.allow:
            continue  # a restriction already stated for this tool always holds
        out[name] = decided
    return out


def gating_mutation_class(surface: str | None, mutation_class: str) -> str:
    """The class the ladder is checked against. An MCP call is always gated as
    ``unknown`` (the hook and the proxy record nothing better, and a capsule's
    recorded class must not grant a permission); a ``record.tool`` call uses the
    class declared in the workload's own code."""
    if surface == TOOL_SURFACE_MCP:
        return "unknown"
    return mutation_class or "unknown"


def decide_intercepted(
    *,
    override: bool | None,
    servable_match: bool,
    permitted: bool,
    permissive: bool,
) -> ToolAction:
    """What happens to one call on an intercepted surface (ADR-0306 D7/D8).

    * ``allow: true`` **and** the operator's ladder flag -> run live (the record,
      if one matches, is consumed but not served);
    * a matched, servable record -> served (``allow: false`` included: serving
      is not re-execution);
    * otherwise the call is a divergence: ``allow: false`` refuses it, even under
      ``--permissive``; strict refuses it; ``--permissive`` runs it live only
      when the ladder flag permits its class.
    """
    if override is True and permitted:
        return "live"
    if servable_match:
        return "serve"
    if override is False or not permissive:
        return "refuse"
    return "live" if permitted else "refuse"


#: What ``--dry-run`` says of one recorded tool call.
Decision = Literal["mock", "allow", "deny", "live", "covered", "not_run"]


@dataclass
class PolicyDecision:
    tool_call_id: str
    tool_name: str
    mutation_class: str
    decision: Decision
    reason: str
    #: Extra words printed after the label in the dry-run report.
    label_note: str = ""


class PolicyEvaluator:
    def __init__(self, replay_policy: dict[str, Any], flags: ReplayFlags) -> None:
        self._policy = replay_policy
        self._flags = flags
        #: Why ``tool_overrides`` was not loaded, when a mode that enforces no
        #: override read a malformed one (A26: a capsule check never fails on it).
        self.overrides_error: str | None = None
        try:
            self._overrides = load_tool_overrides(replay_policy)
        except ReplayPolicyMalformedError as exc:
            # `mocked` and `intervention` run the workload: there an unreadable
            # deny must stop the replay (`mocked` enforces it, `intervention`
            # refuses to start on it). A read-only check (forensic, semantic,
            # exact) of a stored capsule stays readable, with nothing from the
            # file loaded and the reason named in the report.
            if flags.mode in ("mocked", "intervention"):
                raise
            self._overrides = {}
            self.overrides_error = exc.reason

    @property
    def overrides(self) -> dict[str, ToolOverride]:
        return dict(self._overrides)

    # ── what the replayed process enforces ──────────────────────────────────

    def tool_policy_table(self) -> dict[str, Any]:
        """The table written to ``TOOL_POLICY_ENV`` -- tool name -> ``allow``.
        The ladder travels separately (``TOOL_LADDER_ENV``), from the command line."""
        return {"overrides": {n: {"allow": o.allow} for n, o in sorted(self._overrides.items())}}

    def has_deny_override(self) -> bool:
        return any(not o.allow for o in self._overrides.values())

    def unenforceable_overrides(
        self, tool_calls: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """``allow: false`` overrides naming a tool the capsule recorded on a
        transport replay cannot intercept (not MCP ``tools/call``, not
        ``record.tool``): replay cannot stop it running live (ADR-0306 Q5)."""
        denied = {name for name, override in self._overrides.items() if not override.allow}
        transports: dict[str, set[str]] = {}
        for tc in tool_calls if denied else []:
            name = tc.get("tool_name")
            if isinstance(name, str) and name in denied and tool_surface(tc) is None:
                transports.setdefault(name, set()).add(str(tc.get("transport", "unknown")))
        return [
            {"tool_name": name, "transports": sorted(found)}
            for name, found in sorted(transports.items())
        ]

    # ── intervention: no tool is intercepted ────────────────────────────────

    def unheld_denies(self, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Every ``allow: false`` override, for ``intervention``, which installs no
        tool dispatcher (ADR-0300): the re-executed workload may call a denied
        tool whether or not the capsule recorded a call to it, and it would run
        live."""
        found: dict[str, set[str]] = {
            name: set() for name, override in self._overrides.items() if not override.allow
        }
        for tc in tool_calls:
            name = tc.get("tool_name")
            if isinstance(name, str) and name in found:
                found[name].add(str(tc.get("transport", "unknown")))
        return [
            {"tool_name": name, "transports": sorted(transports)}
            for name, transports in sorted(found.items())
        ]

    def intervention_refuses(self) -> bool:
        """A strict intervention does not start on an ``allow: false`` it cannot
        hold. The engine and ``--dry-run`` both ask here."""
        return self.has_deny_override() and not self._flags.permissive

    def override_report(self, tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """``replay_contract.tool_overrides`` (ADR-0306 D11): one entry per
        override, saying whether this replay honours it and why."""
        out: list[dict[str, Any]] = []
        for name, override in sorted(self._overrides.items()):
            recorded = [tc for tc in tool_calls if tc.get("tool_name") == name]
            entry: dict[str, Any] = {
                "tool_name": name, "decision": "allow" if override.allow else "deny",
            }
            if not recorded:
                entry.update(honoured=False, reason=(
                    "override_unused: the capsule records no call to this tool; "
                    "an intercepted call to it is still governed by the override"
                ))
            elif any(tool_surface(tc) is None for tc in recorded):
                transports = sorted({
                    str(tc.get("transport", "unknown"))
                    for tc in recorded if tool_surface(tc) is None
                })
                if override.allow:
                    entry.update(honoured=True, reason=(
                        f"transport {', '.join(transports)} is not intercepted: the "
                        "tool runs live with or without this override"
                    ))
                else:
                    entry.update(honoured=False, reason=(
                        f"override_unenforceable: transport {', '.join(transports)} is "
                        "not intercepted, so replay cannot stop the tool running live"
                    ))
            elif not override.allow:
                entry.update(honoured=True, reason=(
                    "served from the capsule or refused; never run live"
                ))
            else:
                classes = sorted({
                    gating_mutation_class(
                        tool_surface(tc), str(tc.get("mutation_class") or "unknown")
                    )
                    for tc in recorded
                })
                missing = [c for c in classes if not self._flags.permits(c)]
                if missing:
                    flags = sorted({ladder_flag(c) for c in missing})
                    entry.update(honoured=False, reason=(
                        "override_not_honoured: a permission from the capsule needs "
                        f"the operator's {' / '.join(flags)}; the recorded result is "
                        "served instead"
                    ))
                else:
                    entry.update(honoured=True, reason=(
                        "re-executed live: the operator's ladder flag permits "
                        f"mutation_class {', '.join(classes)}"
                    ))
            if override.rationale:
                entry["rationale"] = override.rationale
            out.append(entry)
        return out

    # ── nested coverage (ADR-0306 r3c) ──────────────────────────────────────

    def certainly_served(self, record: dict[str, Any]) -> bool:
        """A mocked replay of this capsule, with these flags and ``replay.yaml``,
        serves *record* whenever its call is made -- and never runs its body.

        The same :func:`decide_intercepted` the replayed process applies, asked
        for both outcomes of matching: a matched call must be served, and an
        unmatched one (the replayed arguments differ) must be refused, not run
        live. The ladder is assumed to permit the tool unless replay fixes its
        gating class (MCP and observed tools are always ``unknown``): a wrapped
        tool's class is declared by the workload's code at replay, not read from
        the capsule, so it may differ from the recorded one. Fails closed: any
        doubt means "not certain", and nothing it wrote is covered."""
        if self._flags.mode != "mocked" or not serves_on_match(record):
            return False
        override = self._overrides.get(str(record.get("tool_name", "")))
        if is_observed_tool_record(record) or tool_surface(record) == TOOL_SURFACE_MCP:
            permitted = self._flags.permits("unknown")
        else:
            permitted = True
        allow = None if override is None else override.allow
        return decide_intercepted(
            override=allow, servable_match=True, permitted=permitted,
            permissive=self._flags.permissive,
        ) == "serve" and decide_intercepted(
            override=allow, servable_match=False, permitted=permitted,
            permissive=self._flags.permissive,
        ) != "live"

    def coverage(self, tool_calls: list[dict[str, Any]]) -> NestedCoverage:
        """Which recorded calls this replay never requests (ADR-0306 r3c): the
        one coverage the engine, ``--dry-run`` and the capture-time summary use."""
        if self._flags.mode != "mocked":
            return NO_COVERAGE
        return nested_coverage(
            [tc for tc in tool_calls if isinstance(tc, dict)], self.certainly_served
        )

    # ── what --dry-run prints ───────────────────────────────────────────────

    def check_tool(
        self,
        tool_call: dict[str, Any],
        coverage: NestedCoverage = NO_COVERAGE,
        *,
        not_run: str | None = None,
    ) -> PolicyDecision:
        """*not_run*: why an intervention re-executes nothing, when it does not."""
        tool_call_id = tool_call.get("tool_call_id", "")
        tool_name = tool_call.get("tool_name", "")
        mutation_class = tool_call.get("mutation_class", "unknown")

        def decided(
            decision: Decision, reason: str,
            note: str = "",
        ) -> PolicyDecision:
            return PolicyDecision(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                mutation_class=mutation_class,
                decision=decision,
                reason=reason,
                label_note=note,
            )

        override = self._overrides.get(tool_name)

        # Mocked mode (ADR-0300, ADR-0306): the same decision the replayed
        # process makes (``decide_intercepted``), for the recorded call.
        if self._flags.mode == "mocked":
            outer = coverage.covering(tool_call)
            if outer is not None:
                # ADR-0306 r3c: an ancestor call is served, so its body -- and
                # this call in it -- never runs; the record is consumed as covered.
                return decided("covered", (
                    f"mocked mode: recorded inside {outer.get('tool_name')!r}, which is "
                    "served from the capsule: its body never runs, so this call is "
                    "never made (consumed as covered)"
                ), str(outer.get("tool_name")))
            return self._check_mocked(tool_call, override, decided)

        # Forensic mode: nothing is allowed to execute
        if self._flags.mode == "forensic":
            return decided("mock", "forensic mode: read-only inspection")

        if self._flags.mode == "intervention":
            return self._check_intervention(override, decided, not_run)

        # semantic and exact run nothing; the legacy table is kept.
        if override is not None:
            return decided(
                "allow" if override.allow else "deny",
                f"tool_override: allow={'true' if override.allow else 'false'}",
            )

        # Safety ladder check
        if self._flags.permits(mutation_class):
            return decided("allow", "permitted by safety flags")

        return decided(
            "deny", f"mutation_class={mutation_class!r} not permitted by current flags"
        )

    def _check_intervention(
        self,
        override: ToolOverride | None,
        decided: Callable[..., PolicyDecision],
        not_run: str | None,
    ) -> PolicyDecision:
        """What ``--mode intervention`` does with a tool: it gates none, so neither
        ``replay.yaml`` nor the ``--allow-*`` flags decide whether a body runs."""
        if not_run is not None:
            return decided("not_run", f"intervention mode: {not_run}, so no tool runs")
        denied = override is not None and not override.allow
        if self.intervention_refuses():
            if denied:
                return decided("deny", (
                    "intervention mode: no tool is intercepted, so tool_override "
                    "allow=false cannot be enforced and a strict replay refuses to "
                    "start (ToolOverrideUnenforceable)"
                ), "replay refuses to start")
            return decided("not_run", (
                "intervention mode: a strict replay refuses to start on an allow=false "
                "override, so no tool runs"
            ), "replay refuses to start")
        base = "intervention mode: not intercepted; runs live if the workload calls it"
        if denied:
            return decided(
                "live", f"{base}, although replay.yaml says allow=false",
                "override cannot be enforced",
            )
        return decided("live", base)

    def _check_mocked(
        self,
        tool_call: dict[str, Any],
        override: ToolOverride | None,
        decided: Callable[..., PolicyDecision],
    ) -> PolicyDecision:
        surface = tool_surface(tool_call)
        if surface is None:
            transport = tool_call.get("transport", "unknown")
            base = f"mocked mode: transport={transport!r} is not intercepted by replay"
            if override is not None and not override.allow:
                if not self._flags.permissive:
                    return decided("deny", (
                        f"{base}; {override.label} cannot be enforced, so a strict "
                        "replay refuses to start (ToolOverrideUnenforceable)"
                    ), "replay refuses to start")
                return decided("live", (
                    f"{base}; {override.label} cannot be enforced: under --permissive "
                    "the tool runs live and override_unenforceable is reported"
                ), "override cannot be enforced")
            if override is not None:
                return decided(
                    "live", f"{base}; the tool runs live ({override.label} changes nothing)"
                )
            return decided("live", f"{base}; the tool runs live")

        if is_not_served_tool_record(tool_call) and not self._flags.permissive:
            # ADR-0306 r3 amendment: an observed LangChain record that cannot
            # be served is known up front; a strict replay refuses to start.
            return decided("deny", (
                f"mocked mode: observed via {surface} (not passed through wrap_tools) "
                f"but not servable ({not_servable_reason(tool_call) or 'a recorded failure'})"
                ": a strict replay refuses to start (ToolSurfaceNotServed)"
            ), "replay refuses to start")

        mutation_class = str(tool_call.get("mutation_class") or "unknown")
        # An observed tool declared no class: the seam gates it as `unknown`,
        # whatever the capsule says (ADR-0306 r3 amendment).
        gating = (
            "unknown" if is_observed_tool_record(tool_call)
            else gating_mutation_class(surface, mutation_class)
        )
        permitted = self._flags.permits(gating)
        unservable = not_servable_reason(tool_call)
        action = decide_intercepted(
            override=None if override is None else override.allow,
            servable_match=unservable is None,
            permitted=permitted,
            permissive=self._flags.permissive,
        )
        gate = (
            f"gated as mutation_class {gating!r}"
            + (" (MCP calls are always gated as unknown)" if surface == TOOL_SURFACE_MCP else "")
        )
        if action == "serve":
            if override is not None and override.allow:
                needs = ladder_flag(gating)
                return decided("mock", (
                    f"mocked mode: served from the capsule via {surface}; {override.label} "
                    f"is a permission from the capsule and is not honoured without the "
                    f"operator's {needs} ({gate})"
                ), f"override not honoured: needs {needs}")
            if override is not None:
                return decided("mock", (
                    f"mocked mode: served from the capsule via {surface}; {override.label}: "
                    "an unmatched call is refused even under --permissive"
                ), "never live")
            ext = tool_call.get("extensions")
            echoed = isinstance(ext, dict) and ext.get(
                "io.novafabric.result_source"
            ) == "model-request-echo"
            return decided("mock", (
                f"mocked mode: served from the capsule via {surface}"
                + ("; the result is the next model request's echo, matched to the "
                   "recorded digest" if echoed else "")
                + "; an unmatched call is refused"
                + (", or under --permissive runs live only if the ladder flag permits "
                   f"it ({gate})")
            ))
        if action == "live":
            if override is not None and override.allow:
                return decided("live", (
                    f"mocked mode: {override.label} and the operator's "
                    f"{ladder_flag(gating)} permits it: re-executed live via {surface}, "
                    "the recorded result is not served"
                ), "override honoured")
            return decided("live", (
                f"mocked mode: intercepted via {surface} but not servable ({unservable}); "
                f"--permissive and the ladder flag permit it ({gate}): runs live"
            ))
        why = f"not servable ({unservable})" if unservable else "no servable record"
        if override is not None and not override.allow:
            tail = f"{override.label}: refused even under --permissive"
        elif self._flags.permissive:
            tail = (
                f"--permissive, but the ladder does not permit it ({gate}; "
                f"needs {ladder_flag(gating)})"
            )
        else:
            tail = "the call is refused, never run live"
        return decided("deny", f"mocked mode: intercepted via {surface} but {why}; {tail}")

    def check_all(
        self, tool_calls: list[dict[str, Any]], *, not_run: str | None = None
    ) -> list[PolicyDecision]:
        coverage = self.coverage(tool_calls)
        return [self.check_tool(tc, coverage, not_run=not_run) for tc in tool_calls]

    def dry_run_report(
        self,
        tool_calls: list[dict[str, Any]],
        *,
        unreadable: dict[str, int] | None = None,
        not_run: str | None = None,
    ) -> str:
        """*unreadable*: per call stream, the lines that are not in *tool_calls* or the
        model calls because they could not be read."""
        decisions = self.check_all(tool_calls, not_run=not_run)
        not_loaded = (
            f"replay.yaml tool_overrides not loaded: {visible(self.overrides_error)}; "
            "--mode mocked refuses this capsule until it is fixed\n"
            if self.overrides_error else ""
        )
        for name, n in (unreadable or {}).items():
            not_loaded += (
                f"{name}: {n} line{'' if n == 1 else 's'} could not be read; not part of "
                "this report or of a replay\n"
            )
        if (
            self._flags.mode == "intervention"
            and not_run is None
            and not self.intervention_refuses()
        ):
            not_loaded += (
                "--mode intervention intercepts no tool: replay.yaml and the --allow-* "
                "flags do not apply, and every tool the re-executed workload calls runs "
                "live\n"
            )
        if not decisions:
            which = "tool calls could be read from" if unreadable else "tool calls in"
            return f"[dry-run] No {which} this capsule.\n" + not_loaded

        lines = ["[dry-run: no execution]\n", "Tool call policy report:\n", not_loaded]
        for d in decisions:
            icon = {
                "mock": "MOCK", "allow": "ALLOW", "live": "LIVE", "not_run": "NOT RUN",
            }.get(d.decision, "DENY")
            if d.decision == "covered":
                icon = f"COVERED by {d.label_note}"
            elif d.label_note:
                icon = f"{icon} ({d.label_note})"
            # Names, classes and reasons quote the capsule: each stays on its line.
            lines.append(
                f"  [{visible(icon)}] {visible(d.tool_name)}  "
                f"mutation_class={visible(d.mutation_class)}  ({visible(d.reason)})\n"
            )
        return "".join(lines)
