from __future__ import annotations

import errno
import math
import os
import sqlite3
from collections.abc import Iterable
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Optional

if TYPE_CHECKING:
    from novafabric.masking import MaskingPipeline

import typer
from rich.console import Console

from novafabric._capsule_fs import CapsuleRootChangedError
from novafabric._command_line import nova_command
from novafabric._paths import default_capsule_dir, registry_db_path
from novafabric._stored_record import StoredRecordError, named_record
from novafabric.capture._finalise_guard import EXIT_STATUS_ATTR
from novafabric.capture.deployment_env import InvalidDeploymentEnvironmentError
from novafabric.capture.orchestrator import (
    OTEL_GENAI_SPANS_REF,
    AssetStatusCheckError,
    CapsuleDirectoryError,
    CaptureOrchestrator,
    check_asset_status,
)
from novafabric.capture.session import InvalidSessionMembershipError
from novafabric.capture.system_id import InvalidSystemIdError
from novafabric.capture.variant import InvalidVariantAttributionError
from novafabric.cli._community import (
    FIRST_CAPSULE_INVITE,
    HINT_ENV,
    hint_enabled,
    is_first_capsule,
)
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import non_empty_path, require_text, sqlite_file_problem
from novafabric.runners import (
    UnknownRunnerError,
    get_runner,
)
from novafabric.runners._types import interrupted_result, process_exit_status


class RunnerName(str, Enum):
    local = "local"
    docker = "docker"
    kubernetes = "kubernetes"
    slurm = "slurm"
    lsf = "lsf"
    pbs = "pbs"

console = Console(emoji=False)


def _parse_runner_option(raw: str) -> tuple[str, str]:
    if "=" not in raw:
        raise typer.BadParameter(
            f"--runner-option must be key=value, got: {raw!r}",
            param_hint="'--runner-option'",
        )
    key, _, value = raw.partition("=")
    key = key.strip()
    if not key:
        raise typer.BadParameter(
            f"--runner-option key cannot be empty: {raw!r}",
            param_hint="'--runner-option'",
        )
    return key, value


def _parse_status_list(raw: str | None) -> list[str] | None:
    """Parse a comma-separated status list into a list of stripped strings."""
    if not raw:
        return None
    return [s.strip() for s in raw.split(",") if s.strip()]


def capture_cmd(
    ctx: typer.Context,
    command: Annotated[list[str], typer.Argument(help="Command and args to capture")],
    output_dir: Annotated[
        Path | None,
        typer.Option(
            "--output-dir", "-o", help="Base directory for capsule runs",
            parser=non_empty_path, metavar="PATH",
        ),
    ] = None,
    runner_name: Annotated[
        RunnerName,
        typer.Option(
            "--runner",
            help="Runner backend for executing the captured command.",
        ),
    ] = RunnerName.local,
    runner_options: Annotated[
        list[str] | None,
        typer.Option(
            "--runner-option",
            help=(
                "Runner-specific option as key=value. "
                "Example: --runner-option image=myorg/agent:latest. The keys each "
                "runner reads are listed in docs/operator-guide.md."
            ),
        ),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            help=(
                "Wall-clock deadline in seconds for the captured command. Default: 600 "
                "for local, docker and kubernetes; slurm, lsf and pbs wait 3600 plus "
                "the time limit requested from the scheduler."
            ),
        ),
    ] = None,
    # C-1.5 — asset status enforcement flags
    asset_ref: Annotated[
        Optional[str],
        typer.Option(
            "--asset",
            help=(
                "Named asset to check before capturing (e.g. my-agent@v1). "
                "Used with --require-asset-status or --warn-if-asset-status."
            ),
        ),
    ] = None,
    require_asset_status: Annotated[
        Optional[str],
        typer.Option(
            "--require-asset-status",
            help=(
                "Comma-separated list of lifecycle statuses the asset must be in "
                "before capture starts. Exits with a non-zero code if not satisfied. "
                "Example: --require-asset-status staging,production"
            ),
        ),
    ] = None,
    warn_if_asset_status: Annotated[
        Optional[str],
        typer.Option(
            "--warn-if-asset-status",
            help=(
                "Comma-separated list of lifecycle statuses that trigger a warning "
                "(but do not block capture). "
                "Example: --warn-if-asset-status development"
            ),
        ),
    ] = None,
    environment: Annotated[
        Optional[str],
        typer.Option(
            "--environment",
            help=(
                "Deployment-environment tag recorded on the capsule as "
                "deployment_environment (ADR-0126): conventionally production | "
                "staging | development | test, or any custom string (e.g. "
                "prod-eu). Recorded verbatim, never inferred. Overrides the "
                "NOVAFABRIC_ENVIRONMENT env var. Distinct from the env.lock "
                "technical environment. Omitted = absent (unknown)."
            ),
        ),
    ] = None,
    system_id: Annotated[
        Optional[str],
        typer.Option(
            "--system-id",
            help=(
                "Experimental: name of the system this run belongs to, recorded on the "
                "capsule as system_id so that nova diff --cycles can check it. "
                "Never inferred. Overrides the NOVAFABRIC_SYSTEM_ID env var. "
                "A value that looks like a secret is refused."
            ),
        ),
    ] = None,
    experiment: Annotated[
        Optional[str],
        typer.Option(
            "--experiment",
            help=(
                "A/B experiment id recorded verbatim in the capsule's optional "
                "variant block (ADR-0116, record-only). Requires --variant and "
                "--variant-source. NovaFabric never assigns variants."
            ),
        ),
    ] = None,
    variant: Annotated[
        Optional[str],
        typer.Option(
            "--variant",
            help=(
                "Active A/B variant (arm) id recorded verbatim in the capsule's "
                "optional variant block (ADR-0116, record-only). Requires "
                "--experiment and --variant-source; overrides the "
                "NOVAFABRIC_VARIANT* env vars. Omitted = no variant recorded."
            ),
        ),
    ] = None,
    variant_label: Annotated[
        Optional[str],
        typer.Option(
            "--variant-label",
            help="Optional human-readable arm name (e.g. control) for the variant block.",
        ),
    ] = None,
    variant_source: Annotated[
        Optional[str],
        typer.Option(
            "--variant-source",
            help=(
                "The EXTERNAL system that assigned the arm (e.g. launchdarkly, "
                "statsig, upstream-router), recorded verbatim as "
                "assignment_source. Required with --variant/--experiment — "
                "NovaFabric never allocates, so it never defaults this."
            ),
        ),
    ] = None,
    variant_assigned_at: Annotated[
        Optional[str],
        typer.Option(
            "--variant-assigned-at",
            help=(
                "Optional RFC 3339 UTC timestamp of the external assignment. "
                "Never defaulted to the capture time."
            ),
        ),
    ] = None,
    session_id: Annotated[
        Optional[str],
        typer.Option(
            "--session-id",
            help=(
                "Session (multi-turn conversation/workflow) this run belongs "
                "to, recorded as the optional session_id back-reference on the "
                "capsule (ADR-0122, experimental). Must be a ULID — create one "
                "with `nova session new`. Overrides NOVAFABRIC_SESSION_ID. "
                "Omitted = a standalone run. Not the parent/child hierarchy."
            ),
        ),
    ] = None,
    session_sequence: Annotated[
        Optional[int],
        typer.Option(
            "--session-sequence",
            help=(
                "Zero-based turn index of this run within --session-id, "
                "recorded as the optional sequence back-reference (ADR-0122). "
                "Requires --session-id; the session.json manifest stays the "
                "authoritative ordered index."
            ),
        ),
    ] = None,
    require_registered: Annotated[
        bool,
        typer.Option(
            "--require-registered",
            help=(
                "Block capture if the named asset (--asset) is not in the registry. "
                "By default, an unregistered asset produces a warning only."
            ),
        ),
    ] = False,
    mark_provenance: Annotated[
        bool,
        typer.Option(
            "--mark-provenance",
            help=(
                "Write a C2PA synthetic-content provenance marker (c2pa-manifest.json) "
                "into the capsule when the run produces model output. It records an "
                "EU AI Act Art.50 disclosure as evidence; it does not mark the output "
                "itself or by itself meet Art.50. "
                "The marker is sealed with the capsule when NovaSeal is configured."
            ),
        ),
    ] = False,
    fast_emit: Annotated[
        bool,
        typer.Option(
            "--fast-emit",
            help=(
                "Install capture hooks lazily in the workload subprocess: a "
                "target SDK is patched only if/when the workload imports it, so "
                "unused SDKs are never imported at startup just to be patched. "
                "Cuts per-run startup cost #2 (ADR-0092 slice B). Fidelity is "
                "unchanged. Runs in-process (not delegated to the daemon)."
            ),
        ),
    ] = False,
    emit_spool: Annotated[
        bool,
        typer.Option(
            "--emit-spool",
            help=(
                "Also write run-boundary EventEnvelope v1 records to the local "
                "event spool ($NOVAFABRIC_SPOOL_DIR, default $NOVAFABRIC_HOME/"
                "spool) so the resident drain can forward them to the collector "
                "tier (ADR-0092 slice C). Off by default; edge stays keyless "
                "(signing happens at the hub). Runs in-process (not delegated)."
            ),
        ),
    ] = False,
    emit_otel_genai: Annotated[
        bool,
        typer.Option(
            "--emit-otel-genai",
            help=(
                "After capture, emit OTel GenAI gen_ai.* spans (OTLP-shaped JSON) "
                "alongside the capsule at <capsule>/otel-genai-spans.json (NF-032, "
                "ADR-0098). Portable, additive; message content is omitted unless "
                "--capture-content is also set. Calls that recorded a log_level "
                "also carry its OTel SeverityNumber projection "
                "(novafabric.severity_number/_text, ADR-0127, experimental)."
            ),
        ),
    ] = False,
    capture_content: Annotated[
        bool,
        typer.Option(
            "--capture-content",
            help=(
                "With --emit-otel-genai, include request messages in the emitted "
                "spans, routed through the ADR-0009 secret-redaction gate and "
                "size-bounded (NF-033 opt-in content bridge). Off by default."
            ),
        ),
    ] = False,
    capture_media: Annotated[
        bool,
        typer.Option(
            "--capture-media",
            help=(
                "EXPERIMENTAL (ADR-0125): store the bytes of multimodal message "
                "parts (inline base64 images/audio/documents on model calls) "
                "content-addressed in the capsule blob store "
                "(outputs/<sha256>.<ext>), bounded per part. Off by default "
                "(ADR-0021 privacy-by-default): parts record reference metadata "
                "only — media_type, sha256 content_hash, byte_size — and the "
                "bytes are discarded after hashing."
            ),
        ),
    ] = False,
    masker: Annotated[
        list[str] | None,
        typer.Option(
            "--masker",
            help=(
                "EXPERIMENTAL (ADR-0135): enable a registered PII masker for "
                "this capture, by 'novafabric.maskers' entry-point name or "
                "dotted import path (repeatable). Maskers run AFTER the "
                "built-in secret scanner — built-ins always run — and every "
                "mask is recorded in redaction-proof.json. "
                "Example: --masker novafabric-email"
            ),
        ),
    ] = None,
    masking_config: Annotated[
        Path | None,
        typer.Option(
            "--masking-config",
            help=(
                "EXPERIMENTAL (ADR-0135): path to a masking.yaml describing "
                "the custom masking pipeline. Defaults to "
                ".novafabric/masking.yaml when that file exists. Absent or "
                "'enabled: false' ⇒ exact ADR-0009 built-in behavior."
            ),
        ),
    ] = None,
    pii_subject: Annotated[
        str | None,
        typer.Option(
            "--pii-subject",
            help=(
                "EXPERIMENTAL (ADR-0314): the data subject this run's PII belongs to. "
                "Detected PII (and literal, case-sensitive occurrences of an id of 4+ "
                "characters) is encrypted "
                "with the subject's AES-256-GCM DEK from $NOVAFABRIC_HOME/dek.db, so "
                "`nova pii erase <id>` makes it unreadable. Requires NOVA_PII_PEPPER. "
                "If the DEK is unavailable the PII is masked instead, never stored "
                "in plaintext. Without --pii-subject PII is not encrypted."
            ),
        ),
    ] = None,
    require_replayable: Annotated[
        bool,
        typer.Option(
            "--require-replayable",
            help=(
                "EXPERIMENTAL: after the capsule is written, exit 4 unless a "
                "strict mocked replay would serve every recorded call "
                "(replayability.json `replayable: full`). Never stops the workload: "
                "it runs and the capsule is written first; a workload that exited "
                "non-zero keeps its own exit code."
            ),
        ),
    ] = False,
    daemon: Annotated[
        bool,
        typer.Option(
            "--daemon/--no-daemon",
            help=(
                "Delegate a plain capture to the warm capture daemon if one is "
                "running (eliminates per-run cold-start). Auto: falls back to "
                "in-process direct spawn when no daemon is reachable. Ignored when "
                "any of --runner/--runner-option/--timeout/--asset/--environment/--system-id/"
                "--experiment/--variant*/--session*/--mark-provenance/--capture-media/"
                "--output-dir are set (those run in-process to honor the flags)."
            ),
        ),
    ] = True,
) -> None:
    """Wrap any shell command and record its execution as a replayable capsule.

    All LLM calls, tool use, stdin/stdout, and timing are recorded.
    The resulting capsule can be replayed, diffed, audited, or sealed.

    Scope: single run. Output written to NOVAFABRIC_HOME/capsules/.

    \b
    Examples:
      # Capture a script
      nova capture python agent.py

      # Gate on asset status before capturing
      nova capture --asset my-agent@v1 --require-asset-status staging,production -- python agent.py

      # Capture using Docker runner
      nova capture --runner docker --runner-option image=myorg/agent:latest python agent.py

      # Set a 5-minute wall-clock deadline
      nova capture --timeout 300 python agent.py

      # Tag the run with its deployment environment (ADR-0126)
      nova capture --environment production -- python agent.py

      # Record which externally assigned A/B variant was active (ADR-0116, record-only)
      nova capture --experiment exp1 --variant arm-b --variant-source statsig -- python agent.py

      # Tag the run as turn 2 of a multi-turn session (ADR-0122, experimental)
      nova capture --session-id 01HZ8S9K3M4YZ2K7N9DPBYK2W0 --session-sequence 2 -- python agent.py

      # Mark AI-generated output for EU AI Act Art.50 (writes c2pa-manifest.json)
      nova capture --mark-provenance python agent.py

      # Encrypt a data subject's PII under its DEK (ADR-0314, experimental)
      NOVA_PII_PEPPER=... nova capture --pii-subject user-42 -- python agent.py

      # Exit 4 unless a strict mocked replay would serve every call (experimental)
      nova capture --require-replayable -- python agent.py
    """
    # Collect args: explicit Argument list + any extra args captured via context
    cmd = list(command) + list(ctx.args)
    if not cmd:
        raise typer.BadParameter("COMMAND is required", param_hint="'COMMAND'")
    # "$UNSET" gave "", which recorded the run as standalone without a word.
    require_text(session_id, "--session-id")

    # ADR-0135 (experimental): resolve the custom masking pipeline before the
    # workload runs — registration is fail-closed, so a mis-configured masker
    # aborts capture at start rather than silently skipping expected masking.
    pipeline: Any = _build_masking_pipeline(masker, masking_config)
    if pii_subject is not None:
        pipeline = _add_pii_envelope_stage(pipeline, pii_subject)

    # Warm-daemon delegation (ADR-0092): only for a *plain* invocation. The thin
    # client forwards argv/cwd/env only, so any flag the daemon worker does not
    # carry forces in-process execution to preserve behavior/fidelity.
    _is_plain = (
        runner_name is RunnerName.local
        and not runner_options
        and timeout is None
        and asset_ref is None
        and require_asset_status is None
        and warn_if_asset_status is None
        and environment is None
        and system_id is None
        and experiment is None
        and variant is None
        and variant_label is None
        and variant_source is None
        and variant_assigned_at is None
        and session_id is None
        and session_sequence is None
        and not require_registered
        and not mark_provenance
        and not fast_emit
        and not emit_spool
        and not emit_otel_genai
        and not capture_media
        and output_dir is None
        and pipeline is None
        and not require_replayable
    )
    if daemon and _is_plain:
        from novafabric._paths import daemon_socket_path

        sock_path = daemon_socket_path()
        if sock_path.exists():
            from novafabric.daemon.client import connect

            try:
                connect(str(sock_path)).close()
            except OSError:
                pass  # not reachable, or not answering → fall through to in-process spawn
            else:
                try:
                    os.execvp("novacap", ["novacap", *cmd])  # never returns on success
                except OSError as exc:
                    # M10: a reachable daemon but no runnable `novacap` (not on
                    # PATH, not executable) must not block the workload — run it
                    # in-process, as if no daemon were running.
                    Console(emoji=False, stderr=True).print(
                        "[yellow]warning:[/yellow] a capture daemon is running but "
                        f"`novacap` could not be started ({escape(exc.strerror or exc)}); "
                        "capturing in-process instead."
                    )

    try:
        runner = get_runner(runner_name.value)
    except UnknownRunnerError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--runner'") from exc

    # inf and nan crashed the batch runners' time-limit arithmetic; zero or less
    # is no deadline a workload can meet.
    if timeout is not None and not (math.isfinite(timeout) and timeout > 0):
        raise typer.BadParameter(
            f"must be a positive number of seconds, got {timeout}", param_hint="'--timeout'"
        )

    options_dict: dict[str, object] = {}
    for raw in runner_options or []:
        key, value = _parse_runner_option(raw)
        options_dict[key] = value

    require_statuses = _parse_status_list(require_asset_status)
    # A requirement that cannot be checked must not read as met.
    if (require_asset_status is not None or require_registered) and not asset_ref:
        raise typer.BadParameter(
            "--require-asset-status and --require-registered need --asset",
            param_hint="'--asset'",
        )
    if require_asset_status is not None and not require_statuses:
        raise typer.BadParameter(
            "must name at least one status", param_hint="'--require-asset-status'"
        )
    warn_statuses = _parse_status_list(warn_if_asset_status)

    # Resolve registry DB path from env (same path used by the registry CLI).
    db_env = os.environ.get("NOVAFABRIC_DB_PATH")
    registry_db_path = Path(db_env) if db_env else None

    if asset_ref and (require_statuses or warn_statuses is not None or require_registered):
        # Here, not in run(): the orchestrator creates the capsule directory first.
        _check_asset_or_exit(
            asset_ref, require_statuses, warn_statuses, require_registered, registry_db_path
        )

    base_dir = output_dir or default_capsule_dir()
    try:
        orch = CaptureOrchestrator(
            base_dir=base_dir,
            runner=runner,
            mark_provenance=mark_provenance,
            fast_emit=fast_emit,
            emit_spool=emit_spool,
            masking_pipeline=pipeline,
            maskers_resolved=True,
            capture_media=capture_media,
            emit_otel_genai=emit_otel_genai,
            otel_capture_content=capture_content,
        )
    except CapsuleDirectoryError as exc:
        # B11: a full disk or unwritable output dir is an operational
        # condition, not a bug. One actionable line, not a traceback.
        console.print(f"[red]Cannot start capture:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from exc

    try:
        result = orch.run(
            command=cmd,
            runner_options=options_dict or None,
            timeout_s=timeout,
            asset_ref=asset_ref,
            environment=environment,
            experiment=experiment,
            variant=variant,
            variant_label=variant_label,
            variant_source=variant_source,
            variant_assigned_at=variant_assigned_at,
            session_id=session_id,
            session_sequence=session_sequence,
            system_id=system_id,
        )
    except (KeyboardInterrupt, SystemExit) as exc:
        # An interrupted capture has no result to print, but its capsule may say that
        # output is missing: the runner's result rides on the interruption.
        stopped = interrupted_result(exc)
        if stopped is not None and stopped.runner_metadata.get("output_capture") == "incomplete":
            _print_incomplete_output(
                stopped.runner_metadata.get("incomplete_streams", ("stdout", "stderr"))
            )
        raise
    except InvalidDeploymentEnvironmentError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--environment'") from exc
    except InvalidSystemIdError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--system-id'") from exc
    except InvalidVariantAttributionError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--variant'") from exc
    except InvalidSessionMembershipError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--session-id'") from exc
    except CapsuleRootChangedError as exc:
        # The capsule directory was swapped (for a link, or another directory)
        # after the post-workload sweep -- by a process the workload left
        # running. Nothing more was written; the capsule is incomplete.
        typer.echo(
            f"[novafabric] ✗ capture integrity: {exc}. The capsule is incomplete "
            "and must not be trusted.",
            err=True,
        )
        raise typer.Exit(code=1) from exc
    except OSError as exc:
        # A full disk (or quota) while the capsule is written is an operational
        # condition, not a bug: one actionable line, not a traceback (as B11 does
        # before the workload starts). The capsule keeps metadata.capture_incomplete
        # (or has no capsule.yaml), so `nova validate` and `nova verify` fail it.
        if exc.errno not in _DISK_FULL_ERRNOS:
            raise
        console.print(
            f"[red]✗ nova capture stopped:[/red] {escape(exc.strerror or str(exc))} "
            f"(errno {escape(exc.errno)}) while writing under {escape(str(base_dir))}. A capsule "
            "it did not finish has no capsule.yaml or carries "
            "metadata.capture_incomplete, and `nova validate` and `nova verify` fail "
            "it. Free space and capture again.",
            soft_wrap=True,
        )
        # A workload that failed keeps its own status; one that succeeded must not
        # read as a successful capture.
        raise typer.Exit(code=getattr(exc, EXIT_STATUS_ATTR, 0) or 1) from exc

    status_icon = "[green]✓[/green]" if result.exit_code == 0 else "[red]✗[/red]"
    if result.runner_status == "failed_setup":
        # The workload never ran. Exit code 127 here is NovaFabric reporting a
        # setup failure, not the workload's own status — and a real program
        # that exits 127 produces the identical code, so the exit code alone
        # cannot carry this. Only runner_status can, so key the message on it.
        detail = result.runner_error or "the runner did not report a reason"
        console.print(f"[red]✗[/red] Workload never started: {escape(detail)}")
    if not result.capsule_written:
        _exit_without_capsule(result.capsule_dir, result.exit_code, require_replayable)
        return
    console.print(
        f"{status_icon} Capsule written: {escape(str(result.capsule_dir))}  "
        f"(run_id={escape(result.run_id)})",
        # One line: a hard wrap splits the path (and the run id in it) for anyone who
        # copies it or reads it from a log.
        soft_wrap=True,
    )
    if result.exit_code != 0 and result.runner_status != "failed_setup":
        console.print(_failed_command_line(result.capsule_dir, result.exit_code), soft_wrap=True)
    if result.unsealed_reason:
        # Review capture-runners-21: a configured seal that failed is not a ✓ alone.
        console.print(
            f"[red]✗[/red] Capsule not sealed: {escape(result.unsealed_reason)} "
            "(recorded as metadata.finalization_error)",
            soft_wrap=True,
        )

    if result.output_incomplete:
        _print_incomplete_output(result.incomplete_streams)

    # Replayability at capture: what a strict mocked replay would do with it.
    replay_line, fully_replayable = _replayability_line(result.replayability)
    console.print(replay_line, soft_wrap=True)
    payload_notice = _omitted_payload_notice(result.capsule_dir)
    if payload_notice:
        console.print(payload_notice, soft_wrap=True)

    # NF-032/033: the orchestrator wrote the OTel GenAI spans inside the capsule
    # before sealing it, so the seal covers them.
    if emit_otel_genai:
        spans_path = result.capsule_dir / OTEL_GENAI_SPANS_REF
        if result.otel_genai_span_count is None:
            console.print(
                "[yellow]![/yellow] OTel GenAI spans were not written (see the warning "
                "above); the capsule is unaffected",
                soft_wrap=True,
            )
        else:
            content_note = "with redacted content" if capture_content else "no content"
            console.print(
                f"[green]✓[/green] OTel GenAI spans: {escape(str(spans_path))} "
                f"({escape(result.otel_genai_span_count)} spans, {escape(content_note)})",
                soft_wrap=True,
            )
            if skipped := result.otel_genai_skipped_lines:
                console.print(
                    f"[yellow]![/yellow] {escape(skipped)} record "
                    f"line{'' if skipped == 1 else 's'} could not be read "
                    f"and ha{'s' if skipped == 1 else 've'} no span",
                    soft_wrap=True,
                )

    if result.exit_code == 0 and os.environ.get("NOVAFABRIC_SUGGEST", "1") != "0":
        _print_suggestion_hint(result.capsule_dir, registry_db_path)
    if result.exit_code == 0:
        _print_first_capsule_invite(result.capsule_dir)
    if result.exit_code != 0:
        raise typer.Exit(code=process_exit_status(result.exit_code))
    if require_replayable and not fully_replayable:
        console.print(
            "[red]✗[/red] --require-replayable: the capsule is not fully replayable "
            f"(exit {escape(REQUIRE_REPLAYABLE_EXIT)}); the workload ran and the capsule "
            "was written",
            soft_wrap=True,
        )
        raise typer.Exit(code=REQUIRE_REPLAYABLE_EXIT)


def _exit_without_capsule(capsule_dir: Path, exit_code: int, require_replayable: bool) -> None:
    """Say that no capsule was written; end with the status the run would have had."""
    console.print(
        f"[red]✗[/red] Capsule not written: {escape(str(capsule_dir))} was replaced or "
        "removed while the workload ran",
        soft_wrap=True,
    )
    if exit_code != 0:
        raise typer.Exit(code=process_exit_status(exit_code))
    if require_replayable:
        raise typer.Exit(code=REQUIRE_REPLAYABLE_EXIT)


def _failed_command_line(capsule_dir: Path, exit_code: int) -> str:
    """Where to read why the command failed.

    Capture stores the command's output instead of passing it through, so without this
    line a failed run shows no reason at all. It names the file and never quotes it.
    """
    outputs = capsule_dir / "outputs"
    status = f"  The command exited with status {process_exit_status(exit_code)}"
    for name in ("stderr.txt", "stdout.txt"):
        if (outputs / name).is_file():
            return f"{status}. Its output is in {escape(str(outputs / name))}"
    return f"{status} and printed nothing."


#: ``errno`` values that mean the capsule's filesystem is full (or over quota).
_DISK_FULL_ERRNOS = frozenset(
    e for e in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) if e is not None
)


#: ``nova capture --require-replayable`` exit status when the capsule is not fully
#: replayable (free in capture's own table: 1 setup, 2 usage, 3 PII scan, 124, 127,
#: 130/128+n; the same value as ``nova replay --require-faithful``).
REQUIRE_REPLAYABLE_EXIT = 4


def _replayability_line(summary: dict[str, Any] | None) -> tuple[str, bool]:
    """The ``replay: ...`` line ``nova capture`` prints, and whether it is ``full``."""
    from novafabric.replay._replayability_summary import describe

    if summary is None:
        return (
            "[yellow]![/yellow] replay: replayability was not assessed for this capsule "
            "(see nova replay --dry-run)",
            False,
        )
    full = summary.get("replayable") == "full"
    icon = "[green]✓[/green]" if full else "[yellow]![/yellow]"
    return f"{icon} {escape(describe(summary))}", full


def _omitted_payload_notice(capsule_dir: Path) -> str | None:
    """One advisory when declared tool calls were stored without their payloads.

    Printed even when the ``replay:`` line says every call is served (a result can be
    recovered from a model request). A count only: no tool name or value.
    """
    from novafabric.replay._replayability_summary import count_omitted_tool_payloads

    count = count_omitted_tool_payloads(capsule_dir)
    if not count:
        return None
    return (
        f"[yellow]![/yellow] {count} declared tool call(s) recorded without direct "
        "argument/result payloads; strict replay may need recapture. "
        "NOVA_CAPTURE_LEVEL=forensic stores more content; review privacy requirements first."
    )


def _add_pii_envelope_stage(pipeline: Any, subject_id: str) -> Any:
    """Append the ADR-0314 per-subject envelope stage after the ADR-0135 maskers.

    Resolved before the workload runs: a missing pepper or an empty subject id is a
    configuration error and aborts at start, never a silent plaintext capture.
    """
    from novafabric.pii.capture_stage import ChainedCaptureStages, SubjectEnvelopeStage

    pepper = os.environ.get("NOVA_PII_PEPPER", "")
    if not pepper:
        raise typer.BadParameter(
            "NOVA_PII_PEPPER must be set to use --pii-subject: the capsule references "
            "the subject only by its HMAC, never by the raw id.",
            param_hint="'--pii-subject'",
        )
    try:
        stage = SubjectEnvelopeStage(subject_id, pepper=pepper.encode("utf-8"))
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="'--pii-subject'") from exc
    return ChainedCaptureStages([pipeline, stage])


def _build_masking_pipeline(
    maskers: list[str] | None,
    masking_config: Path | None,
) -> "MaskingPipeline | None":
    """Resolve the ADR-0135 masking pipeline for this capture (fail-closed).

    An explicit ``--masking-config`` wins over the discovered
    ``.novafabric/masking.yaml``. ``--masker NAME`` entries are appended with
    default bounds. A config or registration error aborts capture *before*
    the workload runs — expected masking is never silently skipped.
    """
    from novafabric.masking import (
        MaskerRegistrationError,
        MaskingConfigError,
        load_project_pipeline,
    )

    try:
        return load_project_pipeline(masking_config, maskers or ())
    except (MaskingConfigError, MaskerRegistrationError) as exc:
        console.print(f"[red]Masking pipeline error (fail-closed):[/red] {escape(str(exc))}")
        raise typer.Exit(code=2) from exc


def _check_asset_or_exit(
    asset_ref: str,
    require_statuses: list[str] | None,
    warn_statuses: list[str] | None,
    require_registered: bool,
    db_path: Path | None,
) -> None:
    """The asset pre-flight of ``nova capture``; exits when a requirement is not met.

    A registry, or an asset in it, that cannot be read refuses a requirement, which would
    otherwise read as met. With ``--warn-if-asset-status`` alone it is a warning: capture does not
    block the workload for a check that never could.
    """
    path = db_path or registry_db_path()
    problem = sqlite_file_problem(path)
    if problem is None:
        try:
            check_asset_status(
                asset_ref, require_statuses, warn_statuses, require_registered, db_path
            )
            return
        except AssetStatusCheckError as exc:
            console.print(
                f"[red]Asset status check failed:[/red] {escape(exc)}", soft_wrap=True
            )
            raise typer.Exit(code=1) from None
        except (sqlite3.Error, OSError) as exc:
            problem = f"the registry database {path} cannot be read ({exc})."
        except StoredRecordError as exc:
            problem = f"{named_record(exc)}."
    if require_statuses or require_registered:
        typer.echo(f"error: asset {asset_ref} cannot be checked: {problem}", err=True)
        raise typer.Exit(code=2)
    typer.echo(f"warning: the status of asset {asset_ref} was not checked: {problem}", err=True)


def _print_suggestion_hint(capsule_dir: Path, db_path: Path | None) -> None:
    """Print a brief hint if the capsule contains unregistered assets."""
    try:
        from novafabric.registry.suggestion_engine import SuggestionEngine

        engine = SuggestionEngine()
        suggestions = engine.analyze(capsule_dir, db_path=db_path)
        if not suggestions:
            return
        by_type: dict[str, int] = {}
        for s in suggestions:
            by_type[s.asset_type] = by_type.get(s.asset_type, 0) + 1
        summary = "  ".join(f"{v} {k}{'s' if v > 1 else ''}" for k, v in sorted(by_type.items()))
        console.print(f"[dim]Unregistered assets detected: {escape(summary)}[/dim]")
        # The directory, not the run id: an id is looked up in the default store only.
        review = nova_command("nova suggest-register", capsule_dir)
        console.print(f"[dim]Run `{escape(review)}` to review.[/dim]", soft_wrap=True)
        console.print("[dim](Suppress with NOVAFABRIC_SUGGEST=0)[/dim]")
    except Exception:
        pass  # suggestion hint is best-effort; never block capture output


def _print_incomplete_output(streams: Iterable[str]) -> None:
    console.print(
        "[yellow]![/yellow] Output is incomplete: part of the command's "
        f"{escape(' and '.join(streams))} may not be in the capsule "
        "(metadata.workload_output: incomplete)",
        soft_wrap=True,
    )


def _print_first_capsule_invite(capsule_dir: Path) -> None:
    """Point a first-time user at Discussions — once, on a terminal, no network."""
    if not (console.is_terminal and hint_enabled() and is_first_capsule(capsule_dir)):
        return
    console.print(f"[dim]{escape(FIRST_CAPSULE_INVITE)}[/dim]")
    console.print(f"[dim](Suppress with {escape(HINT_ENV)}=0)[/dim]")
