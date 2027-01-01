from __future__ import annotations

import textwrap
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from novafabric._capsule_manifest import CapsuleManifestError
from novafabric._command_line import nova_command
from novafabric._oneline import printable, visible
from novafabric._paths import default_replays_dir
from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref
from novafabric.cli._markup import safe as escape
from novafabric.policy import PolicyDeniedError
from novafabric.replay._engine import MASKING_ERROR_TYPE, ReplayEngine
from novafabric.replay._errors import ReplayOverrideUnenforceableError, ReplayUndeclaredToolError
from novafabric.replay._fidelity import REQUIRED_CHECKS, REQUIRED_WHEN_PRESENT
from novafabric.replay._fidelity import VERDICT_FAILED as FIDELITY_FAILED
from novafabric.replay._fidelity import VERDICT_FAITHFUL as FIDELITY_FAITHFUL
from novafabric.replay._flags import ReplayFlags
from novafabric.replay._hermetic import HermeticUnavailableError
from novafabric.replay._intervention import InterventionError
from novafabric.replay._request_compare import TIME_ONLY_NOTE
from novafabric.replay._result import masked_for_display
from novafabric.replay._servability import describe_by_system, served_surface_help_items
from novafabric.replay._undeclared_tools import NOT_KNOWN, RAN_LIVE
from novafabric.replay._unrecorded_model_call import UNRECORDED_MODEL_CALL
from novafabric.replay.environment_gate import (
    EXIT_ENVIRONMENT_MISMATCH,
    ReplayEnvironmentMismatchError,
    validate_environment_value,
)


class ReplayMode(str, Enum):
    mocked = "mocked"
    forensic = "forensic"
    semantic = "semantic"
    exact = "exact"
    intervention = "intervention"


class HermeticBackend(str, Enum):
    auto = "auto"
    bwrap = "bwrap"
    landlock = "landlock"

console = Console(emoji=False)


def replay_cmd(
    capsule: Annotated[
        str,  # as typed: Path drops the "./" that makes it a path, not a run id
        typer.Argument(
            help="Run capsule directory, or a bare run id (printed by `nova capture`, or "
            "written by a framework adapter)."
        ),
    ],
    mode: Annotated[
        ReplayMode,
        typer.Option("--mode", help="Replay mode.")
    ] = ReplayMode.mocked,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report what would execute without running")
    ] = False,
    allow_readonly: Annotated[
        bool,
        typer.Option(
            "--allow-readonly",
            help=(
                "Safety ladder (ADR-0012): permit read-only tools. In mocked mode, "
                "under --permissive an unmatched record.tool call of that class runs "
                "live, and a replay.yaml `allow: true` override for such a tool is "
                "honoured (ADR-0306, experimental). MCP calls always count as "
                "unknown mutation."
            ),
        ),
    ] = False,
    allow_mutating: Annotated[
        bool,
        typer.Option(
            "--allow-mutating",
            help=(
                "Safety ladder (ADR-0012): permit writes/deletes (implies "
                "--allow-readonly); the replay must also pass the policy engine's "
                "replay_mutating check. In mocked mode, under --permissive an "
                "unmatched record.tool call of that class runs live, and a "
                "replay.yaml `allow: true` override for such a tool is honoured "
                "(ADR-0306, experimental)."
            ),
        ),
    ] = False,
    allow_external_side_effects: Annotated[
        bool,
        typer.Option(
            "--allow-external-side-effects",
            help=(
                "Safety ladder (ADR-0012): permit external side effects (implies "
                "--allow-mutating, including its replay_mutating policy check). In "
                "mocked mode, under --permissive an unmatched "
                "record.tool call of that class runs live, and a replay.yaml "
                "`allow: true` override for such a tool is honoured (ADR-0306, "
                "experimental)."
            ),
        ),
    ] = False,
    allow_unknown_mutation: Annotated[
        bool,
        typer.Option(
            "--allow-unknown-mutation",
            help=(
                "Safety ladder (ADR-0012): permit tools of unknown mutation class "
                "(implies every lower rung, including the replay_mutating policy "
                "check). Every MCP call counts as unknown: in "
                "mocked mode this is the flag that lets an unmatched MCP call run "
                "live under --permissive, and that a replay.yaml `allow: true` "
                "override on an MCP tool needs before it re-executes (ADR-0306, "
                "experimental)."
            ),
        ),
    ] = False,
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "--output-dir",
            "-o",
            help="Base dir for replay output (default: $NOVAFABRIC_HOME/replays)",
        ),
    ] = None,
    intervention_file: Annotated[
        Path | None,
        typer.Option(
            "--intervention-file",
            help=(
                "InterventionSpec YAML for --mode intervention "
                "(experimental, ADR-0086)"
            ),
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            help=(
                "Experimental (ADR-0126): only replay a capsule that recorded this "
                "deployment_environment (e.g. staging). Exit 2, before anything "
                "runs, if it recorded another value or none."
            ),
        ),
    ] = None,
    permissive: Annotated[
        bool,
        typer.Option(
            "--permissive",
            help=(
                "mocked mode (ADR-0300): do NOT fail on divergence. A model "
                "call with no recorded response gets an empty reply, unsupported "
                "model surfaces and unanswered model requests run LIVE (printed and "
                "counted), an unmatched intercepted tool call runs "
                "live only if an --allow-* flag permits its mutation class (MCP: "
                "--allow-unknown-mutation; record.tool, Google ADK, OpenAI Agents, "
                "LangChain and Pydantic AI tools: their declared class, LangChain and Agents "
                "tools not passed through wrap_tools: unknown), never "
                "if replay.yaml says `allow: false`, and unconsumed recordings are "
                "only reported. Default is fail-closed. intervention mode: send a "
                "model request with no recorded answer, and start although "
                "replay.yaml says `allow: false` (that mode intercepts no tool)."
            ),
        ),
    ] = False,
    allow_request_changes: Annotated[
        bool,
        typer.Option(
            "--allow-request-changes",
            help=(
                "mocked mode only: a replayed model request whose model or messages "
                "differ from the recorded one is only reported (advisory "
                "model_request_content check), instead of failing the replay. Use it "
                "when you changed a prompt or model on purpose."
            ),
        ),
    ] = False,
    require_faithful: Annotated[
        bool,
        typer.Option(
            "--require-faithful",
            help=(
                "mocked mode only, experimental (ADR-0321): exit 4 unless the replay's "
                "fidelity verdict is `faithful` -- the replay reproduced the recorded "
                "exit code, stdout (UUIDs masked), every file it wrote, renamed or "
                "removed, and the call "
                "sequence, with no divergence and no live call that replay can observe, "
                "in a launched Python process it observed, with something beyond the "
                "exit code compared. Anything required that was not compared or not "
                "observed (a file a served tool wrote, a capsule with no file record) "
                "is `not_compared`, exit 4 "
                "-- and exit 0 when it is, even for a faithful replay of a run "
                "that failed. Network observation coverage that is not complete (for "
                "example a request made through grpc or uvloop) is `not_compared` too, "
                "exit 4. A replay refused before it ran keeps its refusal code."
            ),
        ),
    ] = False,
    hermetic: Annotated[
        bool,
        typer.Option(
            "--hermetic",
            help=(
                "mocked mode only, experimental, Linux (ADR-0322): run the replayed "
                "process tree in a sandbox -- no network beyond its own "
                "loopback (host services included), host filesystem read-only except "
                "a private copy of the working directory (discarded afterwards, the "
                "directory itself is not written) and a temporary directory of the replay; served "
                "model/tool calls still work. Uses bubblewrap (host socket dirs "
                "masked) or, where user namespaces are restricted (stock Ubuntu "
                "24.04), Landlock + seccomp (no TCP at all, loopback included; no "
                "UDP or Unix sockets; permissions and timestamps can still be "
                "changed there); the result names the mechanism and what it "
                "enforces. Refused with exit 5 (error.type HermeticUnavailable), "
                "before anything runs, if no backend can be set up here; never run "
                "un-isolated."
            ),
        ),
    ] = False,
    hermetic_backend: Annotated[
        HermeticBackend | None,
        typer.Option(
            "--hermetic-backend",
            help=(
                "with --hermetic, experimental (ADR-0322): `auto` (default) tries "
                "bwrap, then Landlock + seccomp; `bwrap` or `landlock` is the only "
                "one tried (refused, exit 5, if it is unavailable)."
            ),
            case_sensitive=False,
        ),
    ] = None,
    refuse_undeclared: Annotated[
        bool,
        typer.Option(
            "--refuse-undeclared",
            help=(
                "mocked mode only, experimental: refuse a recorded model reply that asks "
                "for a function the capsule holds no result for, before the reply is "
                "served, so that function never runs. Exit 2 (error.type "
                "UndeclaredToolRefused, status aborted), naming the call. Covers model "
                "calls over the OpenAI Chat Completions, OpenAI Responses and Anthropic "
                "Messages SDKs. Default off: such a function runs live, is named in the "
                "output, and the fidelity verdict is not `faithful`."
            ),
        ),
    ] = False,
) -> None:
    """Re-run a captured run against recorded or mocked LLM responses.

    --mode takes five values. mocked and intervention are replay modes and
    re-run the workload; forensic, exact and semantic are capsule checks that
    execute nothing.
      mocked       — re-runs the command (Python workloads). Serves the
                     recorded model calls listed under "Model calls served"
                     below, and recorded results for MCP ClientSession.call_tool,
                     for functions declared with
                     novafabric.capture.record.tool, for Google ADK tools
                     run with the NovaFabric tool plugin, for OpenAI
                     Agents function tools and for LangChain tools passed
                     through their wrap_tools, and for Pydantic AI function
                     tools of an agent with the NovaFabric tool capability
                     (experimental).
                     Fail-closed: an extra, unmatched or unsupported call, an
                     unconsumed recording, or a changed model request
                     (--allow-request-changes to only report that one) fails
                     the replay (--permissive to only report). A model request
                     with no recorded answer (a call to a model-API path, or to a
                     recorded model host) is refused before it is sent. replay.yaml
                     tool_overrides are enforced on every tool surface:
                     `allow: false` is never run live, `allow: true`
                     re-executes only with the --allow-* flag for its class
                     (experimental). Other tools (HTTP, shell, files, other
                     framework-native tools, undeclared functions) are NOT
                     intercepted: they run live; the connections replay can
                     observe are reported, not blocked. One that a served
                     model reply asked for is named ([LIVE]), and the
                     fidelity verdict is then not `faithful`. MCP requests
                     other than tools/call, smolagents remote code executors
                     and Ray submissions also run live; they are named
                     ([LIVE]) and do not change the verdict. A remote agent
                     reached through the A2A SDK client, LangGraph RemoteGraph
                     or a wrapped Bedrock agent client is refused
      forensic     — read-only: inspects the capsule, runs nothing
      semantic     — does not re-run: scores how similar the recorded LLM
                     responses are to each other (0.0-1.0). Bounded: at most
                     50000 pairs (316 responses with text), 180 s, and no
                     response over 10000 characters; past a limit there is no
                     score and it exits 1. With fewer than 2 responses, or
                     none with text, there is no score either (exit 0)
      exact        — does not re-run: reports whether a byte-exact re-run is
                     possible (deterministic env.lock, seeds, no schema drift, no
                     sign that calls were not captured)
      intervention — experimental: substitute one captured event per an
                     InterventionSpec, re-execute downstream under mocked
                     semantics, emit a diffable counterfactual capsule (a
                     substituted tool result is not delivered: tools run live, and
                     replay.yaml and the --allow-* flags do not apply to them; a
                     replay.yaml `allow: false` makes it refuse to start unless
                     --permissive).
                     A model request with no recorded answer is refused and the
                     replay fails; --permissive sends it

    Capsules written by a framework adapter or novafabric.sdk.agent
    (capture_mode: sdk-decorator) or imported from OpenTelemetry spans record
    no command to re-run: mocked refuses them up front (error.type
    CapsuleNotReplayable, exit 1, and the same under --dry-run); intervention
    emits the counterfactual streams without re-running; exact reports them
    not eligible; forensic and semantic work as usual.

    Model calls served by mocked replay from the capsule:
    {served_model_surfaces}
    A capsule that records a model call none of these serves (a call whose
    response was not recorded, for example: NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off,
    an older capsule, a binary or non-UTF-8 body, a body over the size cap,
    or a client the wire layer does not read, such as urllib3 directly, or
    aiohttp captured below NOVA_CAPTURE_LEVEL=forensic) is
    refused up front too (error.type ModelSurfaceNotServable, exit 1, also
    under --dry-run, which lists each as [LIVE] model call, or as
    "intercepted, not served (no network)" when replay is sure to answer it
    without the network); --permissive runs the replay anyway and reports
    model_calls_not_servable.
    LangChain tools and OpenAI Agents function tools NOT passed through
    wrap_tools are recorded by nova capture and served like wrapped ones
    declared unknown when the capsule holds their
    results (capture level forensic); a capsule whose recorded ones cannot be
    served is refused up front (error.type ToolSurfaceNotServed, exit 1, also
    under --dry-run, which lists each as [NOT SERVED] ... tool call), and
    one with no matching record is refused at the call; --permissive runs them
    live only with --allow-unknown-mutation, and every tool body that runs live
    is counted in tool_calls_live and named in a [LIVE] tool call line
    (experimental).
    Network is observed, not blocked, in every Python process of the replayed
    tree (children that drop the replay's environment, such as MCP stdio
    servers, are observed too); a child that is not Python is counted
    unobserved (replay_contract.child_processes_unobserved) and the network
    count is then a lower bound (network_observation_coverage: partial).
    Counted: IPv4/IPv6 connect() calls on Python sockets, and IPv4/IPv6
    datagrams sent with sendto/sendmsg (also on a direct _socket; once per
    socket and destination).
    Not counted: connections native code opens itself (grpcio, uvloop TCP),
    Unix sockets (named as a gap, coverage partial) and DNS lookups. On Linux,
    loading any other compiled library that can open connections (pyarrow, a
    database driver) also makes the coverage partial; the verdict's reason
    names it. Off Linux a compiled module outside the standard library and a
    short known list, or a library opened by path, does the same. With partial
    coverage the fidelity verdict is never faithful. A
    command that is not Python is not observed itself (only the Python
    processes it starts with the replay's environment report in). A zero
    count never shows that nothing reached the network.
    --hermetic blocks the network instead (experimental, Linux).
    A mocked replay also reports a fidelity verdict (experimental, ADR-0321):
    faithful, diverged, failed or not_compared, against the recorded exit
    code, stdout digest (RFC 4122 UUIDs masked, rule set volatile-ids/1; raw
    stdout/stderr digests advisory), every file the recorded run wrote, renamed
    or removed, and the call sequence. The status (and the exit code) still says
    how the replayed process ended; --require-faithful gates on the verdict
    instead. `faithful` needs positive evidence: the launched program is a
    Python interpreter or a Python script (not a shell, env or uv run wrapper,
    and not started with -I, -E or -S), that process reported its observers
    installed, and something beyond the exit code was compared (recorded stdout,
    a file written again, or a served call), and the network observation
    coverage is complete: with a gap in it a live call cannot be ruled out.
    Without it the verdict is not_compared. Unknown is never "not applicable":
    a recorded file the replay did not write, remove or rename again (a served
    tool's write included), one it opened and did not change, one the run
    wrote and then deleted, a run
    that forked or started a shell or other unobserved program (a compiled
    launcher such as mpirun or srun included; a current limitation), and a
    capsule with no usable file-effects record (an older release, a non-Python
    workload, a container or batch runner) also give not_compared. Nothing is
    excluded for its name or for being deleted; what a documented rule excludes
    is listed.
    It also requires no live call that replay can observe, which is not proof of
    none. An MCP tools/call sent with send_request (or, in the 2.x SDK, request)
    is refused, not served.
    Responses are served by position, so each served request is compared with
    the recorded one (model and messages): a changed one is the divergence
    model_request_mismatch (the response is still served; the replay ends
    failed), and one that cannot be compared gives not_compared. Messages that
    differ only in dates or times of day are noted, not failed (a heuristic),
    unless parallel replies appear swapped: the request is exactly another recorded
    call's, the two finished in the other order than made or were sent each other's
    requests, and their replies differ. With all dates moved, such calls that
    finished in another order than made give not_compared.
    Parallel MCP calls of one tool with the same arguments, on one server or on
    servers of the same or no name, that were answered differently give
    not_compared: each may have been given the other's result.
    --allow-request-changes reports changes without failing or changing the
    verdict. The replay directory holds a replay capsule:
    `nova diff <capsule> <replay-dir>` compares the two runs.

    \b
    Exit codes:
      0  replay succeeded, or a --dry-run the real run would not refuse
      1  replay failed or was aborted (incl. CapsuleSealInvalid -- mocked
         and intervention check a sealed capsule's seal before anything is
         served or run; the other modes report it -- CapsuleNotReplayable,
         ModelSurfaceNotServable, ToolSurfaceNotServed, a
         ReplayContentWithheld refusal -- the run's content policy did not
         store what the replay must serve, and --permissive does not lift it --
         a divergence under the fail-closed default, a replayed command that
         could not be launched: error.type ReplayLaunchError)
      2  --environment did not match the capsule's recorded environment, or
         a file the replay needs (capsule.yaml, replay.yaml, env.lock, a call
         stream) is present but unusable (a link, FIFO, directory): nothing ran;
         or --refuse-undeclared refused a model reply that asks for an undeclared
         function before it ran (error.type UndeclaredToolRefused, status aborted);
         or the project's maskers could not be loaded or could not mask the
         replay capsule (error.type MaskingPipelineError)
      3  mocked and intervention: refused to start (also under --dry-run)
         because a replay.yaml `allow: false` override cannot be enforced
         (error.type ToolOverrideUnenforceable): in mocked, it names a tool
         recorded on a transport replay cannot intercept; intervention
         intercepts no tool, so any such override. --permissive starts anyway
         and reports override_unenforceable
      4  --require-faithful: the fidelity verdict is not `faithful` (partial
         network observation coverage included; it
         replaces the code the replay would otherwise exit with)
      5  --hermetic: the sandbox cannot be set up here (error.type
         HermeticUnavailable, also under --dry-run); nothing ran
      124 mocked/intervention: the replayed command did not finish within 600s
          and was killed (error.type ReplayTimeout, printed and recorded in the
          replay result); a command that itself exits 124 has no error.type
      N  mocked/intervention: the replayed command's own non-zero exit code

    Scope: single capsule.

    \b
    Examples:
      # By run id — the id `nova capture` printed
      nova replay 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # Or by path
      nova replay path/to/my-capsule/

      # Forensic mode — observe without writing
      nova replay --mode forensic 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # Dry-run: show what would execute
      nova replay --dry-run path/to/my-capsule/

      # Mocked, but only report divergences instead of failing
      nova replay --permissive 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # No network for the whole replayed process tree (Linux, bubblewrap)
      nova replay --hermetic 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # CI gate: exit 0 only if the fidelity verdict is faithful
      nova replay --require-faithful 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # CI gate: only replay capsules recorded in staging (exit 2 otherwise)
      nova replay --environment staging --dry-run 01HXAY7M5JZ8R7K4P9DPBYK2WX

      # Counterfactual: what if the model had answered differently?
      nova replay --mode intervention --intervention-file spec.yaml path/to/my-capsule/
    """
    if environment is not None:
        try:
            validate_environment_value(environment)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="'--environment'") from exc
    try:
        capsule_dir = resolve_capsule_ref(capsule)
    except CapsuleRefError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from exc
    from novafabric._capsule_incomplete import incomplete_capsule_warning  # noqa: PLC0415

    incomplete = incomplete_capsule_warning(capsule_dir, "nova replay")
    if incomplete is not None:
        typer.echo(visible(incomplete), err=True)  # stderr: never mixed into a --json result
    if mode is ReplayMode.intervention and intervention_file is None:
        console.print(
            "[red]--mode intervention requires --intervention-file[/red]"
        )
        raise typer.Exit(code=1)
    if intervention_file is not None and mode is not ReplayMode.intervention:
        console.print(
            "[red]--intervention-file only applies to --mode intervention[/red]"
        )
        raise typer.Exit(code=1)
    if permissive and mode not in (ReplayMode.mocked, ReplayMode.intervention):
        console.print("[red]--permissive only applies to --mode mocked or intervention[/red]")
        raise typer.Exit(code=1)
    if allow_request_changes and mode is not ReplayMode.mocked:
        console.print("[red]--allow-request-changes only applies to --mode mocked[/red]")
        raise typer.Exit(code=1)
    if require_faithful and mode is not ReplayMode.mocked:
        console.print("[red]--require-faithful only applies to --mode mocked[/red]")
        raise typer.Exit(code=1)
    if hermetic and mode is not ReplayMode.mocked:
        console.print("[red]--hermetic only applies to --mode mocked[/red]")
        raise typer.Exit(code=1)
    if hermetic_backend is not None and not hermetic:
        console.print("[red]--hermetic-backend only applies with --hermetic[/red]")
        raise typer.Exit(code=1)
    if refuse_undeclared and mode is not ReplayMode.mocked:
        console.print("[red]--refuse-undeclared only applies to --mode mocked[/red]")
        raise typer.Exit(code=1)

    flags = ReplayFlags(
        mode=mode.value,
        dry_run=dry_run,
        allow_readonly=allow_readonly,
        allow_mutating=allow_mutating,
        allow_external_side_effects=allow_external_side_effects,
        allow_unknown_mutation=allow_unknown_mutation,
        output_dir=output_dir,
        intervention_file=intervention_file,
        required_environment=environment,
        permissive=permissive,
        allow_request_changes=allow_request_changes,
        refuse_undeclared=refuse_undeclared,
        hermetic=hermetic,
        hermetic_backend=(hermetic_backend or HermeticBackend.auto).value,
    )

    base = output_dir or default_replays_dir()
    engine = ReplayEngine(capsule_dir=capsule_dir, flags=flags, base_dir=base)
    try:
        result = masked_for_display(engine.run())
    except ReplayEnvironmentMismatchError as exc:
        typer.echo(visible(exc), err=True)
        raise typer.Exit(code=EXIT_ENVIRONMENT_MISMATCH) from exc
    except CapsuleManifestError as exc:
        typer.echo(
            f"cannot replay: {visible(exc)}. Repair or re-capture the capsule (exit 2).",
            err=True,
        )
        raise typer.Exit(code=2) from exc
    except InterventionError as exc:
        console.print(f"[red]✗ Intervention error:[/red] {escape(visible(exc))}")
        raise typer.Exit(code=1) from exc
    except PolicyDeniedError as exc:
        typer.echo(_policy_refusal(exc), err=True)
        raise typer.Exit(code=1) from exc

    if result.status == "dry_run":
        dry_report_path = base / result.replay_id / "dry_run_report.txt"
        if dry_report_path.exists():
            console.print(
                printable(dry_report_path.read_text(encoding="utf-8")),
                end="",
                markup=False,
                highlight=False,
                soft_wrap=True,  # print the report as written, never re-wrapped
            )
        _print_capsule_seal(result.capsule_seal)
        if result.error is not None:
            # The real run would refuse this capsule: fail the dry run too.
            raise typer.Exit(code=_refusal_exit_code(result.error))
        return

    status_icon = "[green]✓[/green]" if result.status == "success" else "[red]✗[/red]"
    result_path = base / result.replay_id
    console.print(
        f"{status_icon} Replay written: {escape(str(result_path))}  "
        f"(replay_id={escape(result.replay_id)}  mode={escape(result.mode)})",
        soft_wrap=True,
    )

    _print_capsule_seal(result.capsule_seal)

    if result.mode == "exact" and result.exact_eligible is not None:
        if result.exact_eligible:
            console.print(
                f"  eligible for exact replay ({escape(result.exact_hash_count or 0)} "
                "model request(s) with inputs)"
            )
        else:
            console.print("  [red]not eligible for exact replay:[/red]")
            for reason in result.exact_reasons or []:
                console.print(f"    - {escape(visible(reason))}")
    if result.mode == "semantic":
        if result.similarity_score is not None:
            console.print(f"  similarity: {result.similarity_score:.4f}")
        # a missing score is explained by the divergence line below

    if result.model_calls_available is not None:
        # ADR-0300: what was actually served, so "✓" never reads as more.
        errors = int((result.replay_contract or {}).get("model_errors_replayed") or 0)
        served_line = (
            f"  model calls: {result.model_calls_mocked} of "
            f"{result.model_calls_available} served from the capsule"
            + (f" ({errors} raised as the recorded error{'s' if errors != 1 else ''})"
               if errors else "")
            + f", {result.model_calls_unmatched or 0} unmatched"
        )
        unserved = int(result.model_calls_not_servable or 0)
        if unserved:
            # ADR-0319: never "0 of 0" while a recorded call could not be served.
            by_system = (result.replay_contract or {}).get(
                "model_calls_not_servable_by_system"
            ) or {}
            recorded = int(result.model_calls_available or 0) + unserved
            live_calls = int((result.replay_contract or {}).get("model_calls_live") or 0)
            served_line = (
                f"  model calls: {result.model_calls_mocked} of {recorded} recorded "
                "served from the capsule"
                + (f" ({errors} raised as the recorded error{'s' if errors != 1 else ''})"
                   if errors else "")
                + f", {result.model_calls_unmatched or 0} unmatched; {unserved} NOT "
                f"servable ({describe_by_system(by_system)}) — not served from the "
                f"capsule; {live_calls} model call{'s' if live_calls != 1 else ''} "
                "counted live"
            )
            # The system names and hosts are the capsule's.
            console.print(visible(served_line), style="yellow", markup=False, highlight=False)
        else:
            console.print(served_line)
        not_intercepted = (result.tool_calls_recorded or 0) - (
            result.tool_calls_available or 0
        )
        console.print(
            "  tool calls (MCP call_tool, record.tool, ADK, Agents SDK, LangChain, Pydantic AI): "
            f"{escape(result.tool_calls_mocked)} of "
            f"{escape(result.tool_calls_available or 0)} served, "
            f"{escape(result.tool_calls_live or 0)} live, "
            f"{escape(result.tool_calls_unmatched or 0)} unmatched; "
            f"{escape(not_intercepted)} recorded on surfaces replay does not intercept"
        )
        contract = result.replay_contract or {}
        echoed = (contract.get("tool_calls_mocked_by_source") or {}).get("model-request-echo")
        if echoed:
            # ADR-0306 r3: results the record did not keep, recovered from the
            # next recorded model request under the recorded digest.
            console.print(
                f"  {escape(echoed)} of the served tool results came from the next recorded "
                "model request (matched to the recorded result digest)"
            )
        # Name every tool call that ran live, as the dry run names each [LIVE] call.
        for entry in contract.get("tool_calls_live_by_tool") or []:
            if not isinstance(entry, dict):
                continue
            count = int(entry.get("count") or 0)
            console.print(
                f"  [LIVE] tool call ({visible(entry.get('surface'))}: "
                f"{visible(entry.get('tool_name'))})"
                + (f" x{count}" if count > 1 else "")
                + " — not served from the capsule",
                style="yellow",
                markup=False,
                highlight=False,
            )
        for entry in contract.get("tool_calls_undeclared") or []:
            if not isinstance(entry, dict) or entry.get("outcome") not in _UNDECLARED_SAID:
                continue
            count = int(entry.get("count") or 0)
            console.print(
                visible(
                    ("  [LIVE]" if entry["outcome"] == RAN_LIVE else "  [LIVE?]")
                    + f" tool call (undeclared: {entry.get('tool_name')})"
                    + (f" x{count}" if count > 1 else "")
                    + f" — {_UNDECLARED_SAID[entry['outcome']]}"
                ),
                style="yellow", markup=False, highlight=False,
            )
        rerun = contract.get("tool_calls_not_interceptable_tools") or []
        if rerun:
            console.print(
                visible(
                    f"  [LIVE] recorded tool(s) replay does not intercept: {', '.join(rerun)} "
                    "— each ran live if the workload called it again"
                ),
                style="yellow", markup=False, highlight=False,
            )
        not_listed = int(contract.get("tool_calls_live_by_tool_not_listed") or 0)
        if not_listed:
            console.print(
                f"  [LIVE] … and {not_listed} more tool(s) not listed",
                style="yellow", markup=False, highlight=False,
            )
        echo = contract.get("tool_result_echo")
        if isinstance(echo, dict) and any(
            echo.get(k) for k in ("matched", "mismatched", "not_checked")
        ):
            # ADR-0306 D10: undeclared functions' results, as sent back to the model.
            console.print(
                f"  tool-result echoes (undeclared functions): {echo.get('matched', 0)} "
                f"matched, {echo.get('mismatched', 0)} mismatched (report-only), "
                f"{echo.get('not_checked', 0)} not checked",
                markup=False,
            )
        _print_network(
            contract, blocked=(result.hermetic or {}).get("mechanism") == "landlock"
        )
        _print_live_reach(contract.get("live_reach"))
        if result.hermetic is not None:
            _print_hermetic(result.hermetic)
    masking_failed = (result.error or {}).get("type") == MASKING_ERROR_TYPE
    if result.error and (
        result.status == "aborted"
        or masking_failed
        or result.error.get("type") in _STOP_REASONS_THE_EXIT_CODE_CANNOT_SHOW
    ):
        # A masker error quotes the operator's own config and may span lines; every
        # other message may quote the capsule and stays on one.
        shown = printable if masking_failed else visible
        console.print(
            shown(f"  {result.error.get('type', 'error')}: {result.error.get('message', '')}"),
            style="red",
            markup=False,
        )
    if result.divergence_reason:
        colour = "red" if result.status == "failure" else "yellow"
        said = visible(result.divergence_reason)
        console.print(f"  [{escape(colour)}]divergence: {escape(said)}[/{escape(colour)}]")
    if permissive and result.mode == "mocked":
        contract = result.replay_contract or {}
        _print_model_calls(
            int(contract.get("model_calls_live") or 0), 0,
            [str(d.get("message", "")) for d in contract.get("divergences") or []
             if d.get("kind") == UNRECORDED_MODEL_CALL],
            blocked=int(contract.get("model_calls_blocked") or 0),
        )
    if result.mode == "intervention" and result.intervention is not None:
        _print_model_calls(
            int(result.intervention.get("model_calls_live") or 0),
            int(result.intervention.get("model_calls_refused") or 0),
            [str(m) for m in result.intervention.get("model_call_messages") or []],
        )
        _print_live_reach(result.intervention.get("live_reach"))

    if result.env_warnings:
        for w in result.env_warnings:
            console.print(f"  [yellow]⚠ {escape(visible(w.get('message', '')))}[/yellow]")

    if result.fidelity is not None:
        _print_fidelity(result.fidelity)

    if result.intervention is not None and result.intervention.get("output_capsule_removed"):
        console.print(
            "  [yellow]⚠ no output capsule: "
            f"{escape(visible(result.intervention['output_capsule_removed']))}[/yellow]",
            highlight=False,
        )

    if result.intervention is not None and not result.intervention.get(
        "substitution_delivered_to_workload", True
    ):
        console.print(
            "  [yellow]⚠ substitution not delivered to the re-executed workload: "
            f"{escape(visible(result.intervention.get('substitution_note', '')))}[/yellow]",
            highlight=False,
        )

    if result.replay_capsule_ref is not None and (
        result_path / result.replay_capsule_ref
    ).is_file():
        # The replay by path: `nova diff` looks a bare id up among captured runs only.
        console.print(
            f"  compare with the recorded run: {nova_command('nova diff', capsule, result_path)}",
            markup=False, highlight=False, soft_wrap=True,
        )

    if result.error and (result.status == "aborted" or masking_failed):
        raise typer.Exit(code=_refusal_exit_code(result.error))
    if require_faithful:
        fidelity = result.fidelity or {}
        verdict = fidelity.get("verdict")
        if verdict != FIDELITY_FAITHFUL:
            why = f": {fidelity['reason']}" if fidelity.get("reason") else ""
            console.print(
                f"  --require-faithful: fidelity verdict is {verdict or 'absent'}"
                f"{printable(why)} (exit {EXIT_NOT_FAITHFUL})",
                style="red",
                markup=False,
            )
            raise typer.Exit(code=EXIT_NOT_FAITHFUL)
        return
    if result.status not in ("success", "dry_run"):
        raise typer.Exit(code=result.exit_code or 1)


#: Placeholder in :func:`replay_cmd`'s docstring for the served model surfaces.
SERVED_SURFACES_PLACEHOLDER = "{served_model_surfaces}"


def render_served_surfaces(indent: str = "    ", width: int = 76) -> str:
    """The served model surfaces of :data:`SERVED_SURFACES`, one wrapped ``-`` item
    each, for ``nova replay --help``. Built from the table, so the help cannot
    list a surface replay does not serve, or miss one it does."""
    items = [
        textwrap.fill(
            summary,
            width=width,
            initial_indent=f"{indent}  - ",
            subsequent_indent=f"{indent}    ",
        )
        for summary in served_surface_help_items()
    ]
    # The placeholder line already carries *indent*: drop it from the first item only.
    return "\n".join(items)[len(indent) :]


if replay_cmd.__doc__ is not None:  # None under ``python -OO``
    replay_cmd.__doc__ = replay_cmd.__doc__.replace(
        SERVED_SURFACES_PLACEHOLDER, render_served_surfaces()
    )


#: Exit code of ``--require-faithful`` when the verdict is not ``faithful`` (ADR-0321).
EXIT_NOT_FAITHFUL = 4


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _print_model_calls(
    live: int, refused: int, messages: list[str], *, blocked: int = 0
) -> None:
    """Model calls the capsule holds no answer for: sent (``--permissive``), let through
    but blocked by the sandbox, or refused."""
    if live:
        console.print(
            f"  ✗ sent live (--permissive): {_plural(live, 'model call')}",
            style="yellow", markup=False, highlight=False,
        )
    if blocked:
        console.print(
            f"  ✗ blocked by --hermetic (--permissive): {_plural(blocked, 'model call')}",
            style="yellow", markup=False, highlight=False,
        )
    if refused:
        console.print(
            f"  ✗ refused, not sent: {_plural(refused, 'model call')} with no recorded "
            "answer (--permissive lets the workload go on)",
            style="red", markup=False, highlight=False,
        )
    for message in list(dict.fromkeys(messages))[:5]:
        console.print(f"    {visible(message)}", markup=False, highlight=False)


def _print_network(contract: dict[str, Any], *, blocked: bool = False) -> None:
    """The network line and, when children were started, what was observed of them.

    ADR-0304: observed, never blocked by the observer (*blocked*: the Landlock sandbox
    lets no connection out, and the line says so). ADR-0319: the count covers the
    processes that reported in; a child that did not is named as unobserved and the
    count is then a lower bound -- never a bare "0". Only ``socket.socket.connect`` /
    ``connect_ex`` on IPv4/IPv6 is counted, so the line says so; a contract with
    ``network_observed: false`` says the network was not observed.
    """
    children = int(contract.get("child_processes_spawned") or 0)
    observed = int(contract.get("child_processes_network_observed") or 0)
    unobserved = int(contract.get("child_processes_unobserved", children) or 0)
    if contract.get("network_observed") is False:
        console.print(
            "  network: not observed — no Python process of the replay reported its "
            "connections (a command that is not Python, for example); this is not a "
            "count of zero",
            markup=False, highlight=False,
        )
    elif contract.get("network_observed"):
        live = int(contract.get("network_connections_live") or 0)
        where = ", ".join(contract.get("network_destinations") or [])
        line = (
            f"  network: {live}{'+' if contract.get('network_connections_capped') else ''}"
            f" connect attempt{'s' if live != 1 else ''} from the replayed Python process"
            + (f" and {_plural(observed, 'observed child process', 'observed child processes')}"
               if observed else "")
            + (f" ({where})" if where else "")
            + (" — observed, and blocked by --hermetic" if blocked
               else " — observed, not blocked")
            + "; counted: IPv4/IPv6 connect() on Python sockets "
            "and datagrams sent with sendto/sendmsg (also on a direct _socket), not native "
            "code (grpcio, uvloop, a database driver), Unix sockets or DNS lookups"
        )
        if (
            unobserved
            or contract.get("network_observation_gaps")
            or contract.get("child_processes_capped")
            or contract.get("launched_process_observed") is False  # a wrapper ran unseen
            or contract.get("network_observation_coverage") == "partial"  # any other reason
        ):
            line += "; a lower bound (network_observation_coverage: partial)"
        console.print(visible(line), markup=False, highlight=False)
        _print_unserved_network(contract)
        lookups = int(contract.get("network_name_lookups") or 0)
        if lookups:
            console.print(
                f"  name lookups: {lookups} through Python's socket module (a name server may "
                "have been asked); not connections, not in the fidelity verdict",
                markup=False, highlight=False,
            )
    if not children:
        return
    names = visible(", ".join(contract.get("child_processes_argv0") or []) or "unnamed")
    started = (
        f"{children}{'+' if contract.get('child_processes_capped') else ''} child "
        f"process{'es' if children != 1 else ''} started during the replay ({names})"
    )
    if unobserved:
        console.print(
            f"  ⚠ {started}; {unobserved} not observed: "
            f"{'their' if unobserved != 1 else 'its'} network activity is unknown, so the "
            "network count above is a lower bound (non-Python programs, or Python started "
            "without the replay's environment); file activity is not observed "
            "(network_observation_coverage: partial)",
            style="yellow", markup=False, highlight=False,
        )
    else:
        who = "all reported in (their" if children != 1 else "it reported in (its"
        console.print(
            f"  {started}; {who} Python-socket connect() calls are counted above); "
            "file activity is not observed",
            markup=False, highlight=False,
        )


def _print_live_reach(reached: Any) -> None:
    """What the re-run used that replay neither serves nor refuses (``_live_reach``)."""
    if not reached:
        return
    console.print(
        visible(
            f"  ⚠ [LIVE] reached by the re-run, not served from the capsule: "
            f"{', '.join(str(name) for name in reached)}"
        ),
        style="yellow", markup=False, highlight=False,
    )


def _print_unserved_network(contract: dict[str, Any]) -> None:
    """W0 (ADR-0319 amendment): connect attempts past loopback no served surface
    answered -- a divergence in a strict replay, reported under ``--permissive``."""
    unserved = int(contract.get("network_connections_unserved") or 0)
    if not unserved:
        return
    where = visible(", ".join(contract.get("network_destinations_unserved") or []))
    line = (
        f"  ✗ unserved network: {_plural(unserved, 'non-loopback connection attempt')}"
        f" no served surface answered ({where})"
    )
    if contract.get("unserved_network_policy") == "reported":
        console.print(
            line + " — reported (--permissive); strict mode fails on it (unserved_network)",
            style="yellow", markup=False, highlight=False,
        )
    else:
        console.print(
            line + " — divergence unserved_network: the replay is not offline",
            style="red", markup=False, highlight=False,
        )


def _print_hermetic(hermetic: dict[str, Any]) -> None:
    """ADR-0322: one line saying the run was sandboxed, and what was not measured."""
    mechanism = hermetic.get("mechanism")
    if mechanism == "landlock":
        where = "no TCP even to loopback, no UDP or Unix sockets"
        detail = f"landlock ABI {hermetic.get('landlock_abi')} + seccomp"
    else:
        where = "beyond the sandbox's own loopback"
        version = hermetic.get("bwrap_version")
        detail = f"{mechanism}" + (f" {version}" if version else "")
    gaps = ", ".join(hermetic.get("not_enforced") or []) or "none"
    blocked = hermetic.get("connections_blocked")
    counted = (
        "blocked attempts are not counted from outside the process"
        if blocked is None
        else f"blocked connect() calls counted from outside the process: {blocked}"
    )
    console.print(
        f"  hermetic: network {hermetic.get('network')} {where}, "
        f"filesystem {hermetic.get('filesystem')} ({detail}); not enforced: {gaps}; "
        f"{counted} (counting: {hermetic.get('counting')})",
        markup=False, highlight=False,
    )


def _print_capsule_seal(seal: dict[str, str] | None) -> None:
    """ADR-0332: the seal state read before the replay; nothing when there is none."""
    if seal is None:
        return
    state, reason = seal.get("state"), seal.get("reason")
    if state == "unsealed":
        line, colour = "unsealed — what was replayed is an unauthenticated record", "yellow"
    elif state == "verified" and reason:
        line = f"verified, but it does not cover every file replay reads ({reason})"
        colour = "yellow"
    elif state == "verified":
        line, colour = "verified", "green"
    else:
        line, colour = f"invalid ({reason})", "red"
    console.print(f"  capsule seal: {visible(line)}", style=colour, markup=False, highlight=False,
                  soft_wrap=True)


#: What a ``faithful`` verdict covers, printed with it.
FIDELITY_SCOPE = (
    "the launched Python process and the Python children that reported in, the "
    "intercepted call surfaces, IPv4/IPv6 connect() on Python sockets, and the compared "
    "outputs (files those processes opened for writing, renamed or removed); not proof "
    "that nothing else ran, was contacted or changed"
)


#: What is said of an undeclared tool call, by its recorded outcome; the others ran nothing.
_UNDECLARED_SAID = {
    RAN_LIVE: "the capsule holds no result for it, and the workload sent one to the model",
    NOT_KNOWN: "the capsule holds no result for it; whether the workload ran it is not known",
}


def _print_fidelity(fidelity: dict[str, Any]) -> None:
    """One line: the verdict, the checks that differ and those not compared."""
    verdict = str(fidelity.get("verdict"))
    checks = [c for c in fidelity.get("checks") or [] if isinstance(c, dict)]
    differs = [
        str(c.get("name")) for c in checks if c.get("equal") is False and not c.get("advisory")
    ]
    advisory = [str(c.get("name")) for c in checks if c.get("equal") is False and c.get("advisory")]
    uncompared = [
        str(c.get("name")) for c in checks
        if c.get("equal") is None
        and (
            c.get("name") in REQUIRED_CHECKS + REQUIRED_WHEN_PRESENT
            or (
                c.get("name") in ("model_request_content", "undeclared_tool_calls")
                and not c.get("advisory")
            )
        )
    ]
    line = f"  fidelity: {verdict}"
    if differs:
        line += f" — differs: {', '.join(differs)}"
    if uncompared:
        line += f" — not compared: {', '.join(uncompared)}"
    if advisory:
        line += f" — also differs (advisory, not in the verdict): {', '.join(advisory)}"
    if verdict == FIDELITY_FAILED and fidelity.get("reason"):
        line += f" — {fidelity['reason']}"
    colour = "green" if verdict == FIDELITY_FAITHFUL else "yellow"
    console.print(visible(line), style=colour, markup=False, highlight=False)
    if verdict == FIDELITY_FAITHFUL:  # a verdict never without its scope
        console.print(f"    scope: {FIDELITY_SCOPE}", markup=False, highlight=False)
    if fidelity.get("recorded_call_substitution_exercised") is False:  # absent: unknown
        console.print(
            "    recorded calls: none were served, so no recorded model or tool call was "
            "checked (coverage note, not a safety claim)",
            markup=False, highlight=False,
        )
    for check in checks:  # a tool call that ran no function replay knows of
        if check.get("name") == "undeclared_tool_calls" and check.get("advisory"):
            console.print(
                f"    note: {visible(check.get('note'))}",
                style="yellow", markup=False, highlight=False,
            )
    for check in checks:  # why a required check could not be computed
        if check.get("name") in uncompared and check.get("note"):
            console.print(
                f"    {visible(check.get('name'))}: {visible(check.get('note'))}",
                style="yellow", markup=False, highlight=False,
            )
    for check in checks:  # told apart from a change, and said
        note = str(check.get("note") or "")
        if check.get("equal") is True and TIME_ONLY_NOTE in note:
            console.print(f"    note: {visible(note)}", markup=False, highlight=False)
    for check in checks:  # which calls sent something else
        if check.get("name") == "model_request_content" and check.get("equal") is False:
            how = (
                "allowed by --allow-request-changes, not in the verdict"
                if check.get("advisory")
                else "--allow-request-changes if the change is intended"
            )
            console.print(
                "    warning: model requests differ from the recording "
                f"({how}): {visible(check.get('note'))}",
                style="yellow", markup=False, highlight=False,
            )
    files = next((c for c in checks if c.get("name") == "file_effects"), {})
    stated = {
        "matched": f"file effects: {files.get('replayed')} recorded, all compared and matching",
        "no_file_effects": "file effects: none (the complete record lists no file effect)",
    }.get(str(files.get("finding")))
    if stated and files.get("equal") is True:
        console.print(f"    {stated}", markup=False, highlight=False)
    excluded = [e for e in files.get("excluded") or [] if isinstance(e, dict)]
    if excluded:  # never silently: each with the observed rule that excluded it
        named = ", ".join(f"{e.get('path')} ({e.get('rule')})" for e in excluded[:5])
        more = f" (+{len(excluded) - 5} more)" if len(excluded) > 5 else ""
        if files.get("content_withheld"):  # the rules still, one per excluded path
            named = ", ".join(str(e.get("rule")) for e in excluded[:5])
            named = f"{len(excluded)} path(s), names withheld: {named}"
        console.print(
            f"    excluded from the file comparison: {visible(named)}{more}",
            markup=False, highlight=False,
        )
    for check in checks:  # a file the replay changed: name it (first 5)
        diffs = check.get("differences") if check.get("equal") is False else None
        if isinstance(diffs, list) and diffs and check.get("content_withheld"):
            console.print(
                f"    {check.get('name')}: {len(diffs)} file(s) listed in replay_result.yaml, "
                "file names withheld at this capture level (NOVA_CAPTURE_LEVEL=forensic "
                "keeps them)",
                style=colour, markup=False, highlight=False,
            )
        elif isinstance(diffs, list) and diffs:
            paths = [str(d.get("path")) for d in diffs[:5] if isinstance(d, dict)]
            more = f" (+{len(diffs) - len(paths)} more)" if len(diffs) > len(paths) else ""
            text = (
                f"written only by the replay (advisory, not in the verdict): {', '.join(paths)}"
                if check.get("advisory")
                else f"{check.get('name')}: {', '.join(paths)}"
                + " differ from the recording"
            )
            line = visible(text) + more
            console.print(f"    {line}", style=colour, markup=False, highlight=False)


#: A replay that stopped for one of these exits with a code the replayed command could
#: also return itself (124 on a timeout, 1 on a launch error), so the reason is printed.
_STOP_REASONS_THE_EXIT_CODE_CANNOT_SHOW = frozenset({"ReplayTimeout", "ReplayLaunchError"})


def _policy_refusal(denied: PolicyDeniedError) -> str:
    """What the ``replay_mutating`` gate refused, and what a permit takes.

    No option of this command supplies a role, so the message must not suggest one.
    """
    reason = visible(denied.reason) or "the policy gave no reason"
    return (
        f"error: replay refused: the replay_mutating policy denied it: {reason} "
        f"(decision_id={denied.decision_id})\n"
        'nova replay asks the policy about subject.user "cli" with no roles, and no option '
        "supplies one. Replay without --allow-mutating, --allow-external-side-effects and "
        "--allow-unknown-mutation, or use a policy bundle (NOVAFABRIC_POLICY_BUNDLE_PATH: "
        "a copy of the built-in one) whose novafabric.defaults.replay_mutating policy "
        "allows this; a bundle needs opa on PATH."
    )


def _refusal_exit_code(error: dict[str, Any]) -> int:
    """Exit status of a replay refused before anything ran."""
    if error.get("type") == MASKING_ERROR_TYPE:
        return 2  # as `nova capture` exits for the same config
    if error.get("type") == ReplayOverrideUnenforceableError.error_type:
        return ReplayOverrideUnenforceableError.exit_code
    if error.get("type") == HermeticUnavailableError.error_type:
        return HermeticUnavailableError.exit_code
    if error.get("type") == ReplayUndeclaredToolError.error_type:
        return ReplayUndeclaredToolError.exit_code
    return 1
