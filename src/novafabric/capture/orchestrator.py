from __future__ import annotations

import logging
import os
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any

from novafabric import _fast_yaml
from novafabric._capsule_fs import (
    pin_capsule_root,
    read_capsule_file,
    read_capsule_text_or_none,
    replace_capsule_file,
    with_capsule_root_pins,
)
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._lines import split_lines
from novafabric._paths import (
    abbreviate_home,
    absolute_path,
    absolute_path_env,
    unwritable_home_hint,
)
from novafabric.capture._finalise_guard import (
    capsule_to_protect,
    defer_signals,
    guard_finalisation,
)
from novafabric.capture._output_tail import remove_partial_tails, watch_output
from novafabric.capture._ulid import new_span_id, new_ulid
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.deployment_env import (
    resolve_deployment_environment,
    unconventional_warning,
)
from novafabric.capture.env import (
    capture_environment,
    dump_env_lock,
    host_info,
    runner_context,
    slurm_context_from_runner,
)
from novafabric.capture.event_recorder import with_process_recorder_scope
from novafabric.capture.finalize import (
    evidence_digests,
    extend_masker_results,
    finalize_capsule,
    record_unsealed,
    seal_capsule,
    settle_masked_media,
    write_redacted_manifest,
)
from novafabric.capture.git_context import git_context
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.replay import minimal_replay_policy
from novafabric.capture.secrets import (
    SecretScannerV0,
    mask_secret_flag_values,
    recompute_chain_hash,
    redact_secrets_in_text,
)
from novafabric.capture.session import resolve_session_membership
from novafabric.capture.system_id import resolve_system_id
from novafabric.capture.tamper import (
    inspect_capsule_after_workload,
    record_tamper_in_manifest,
    record_tamper_in_proof,
    tamper_message,
)
from novafabric.capture.variant import resolve_variant_attribution
from novafabric.capture.workload_hooks import collect_active_hooks, wire_capture_metadata
from novafabric.cost.usage_types import usage_totals_from_model_calls
from novafabric.mcp.exchanges import count_tool_call_lines
from novafabric.runners import LocalRunner, RunnerJobSpec, RunnerSpec
from novafabric.runners._options import RunnerOptionError, coerce_str_dict
from novafabric.runners._types import interrupted_result

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha256(data: bytes) -> str:
    import hashlib
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _event_stream_refs(capsule_dir: Path) -> dict[str, str]:
    """Return manifest refs for event-stream files that exist and are non-empty.

    The EventRecorder (v0.16.0) writes ``network_events.jsonl``,
    ``file_events.jsonl`` and ``human_approvals.jsonl`` only when the
    corresponding events occur. We add a manifest ref only when the file has
    content so downstream consumers (eval harnesses, the dashboard, compliance
    exporters) can rely on a referenced stream actually existing.
    """
    refs: dict[str, str] = {}
    _streams = {
        "network_events_ref": "network_events.jsonl",
        "file_events_ref": "file_events.jsonl",
        "human_approvals_ref": "human_approvals.jsonl",
    }
    for ref_key, filename in _streams.items():
        try:
            st = os.lstat(capsule_dir / filename)  # a link is not a stream
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_size > 0:
            refs[ref_key] = filename
    return refs


def _incomplete_streams(metadata: dict[str, Any]) -> list[str]:
    """The streams that may lack output; a runner that names none means both."""
    if metadata.get("output_capture") != "incomplete":
        return []
    return list(metadata.get("incomplete_streams", ("stdout", "stderr")))


def _extra_env(runner_options: dict[str, Any] | None) -> dict[str, str]:
    """``runner_options["extra_env"]``; empty when the runner will refuse it anyway."""
    try:
        return coerce_str_dict((runner_options or {}).get("extra_env"), name="extra_env")
    except RunnerOptionError:
        return {}


def _record_removed_tail(metadata: dict[str, Any], stream: str, length: int) -> None:
    """*metadata* of a run whose *stream* loses its last *length* bytes."""
    key = f"{stream}_truncated_bytes"
    metadata[key] = metadata.get(key, 0) + length
    streams = list(dict.fromkeys((*_incomplete_streams(metadata), stream)))
    metadata.update(output_capture="incomplete", incomplete_streams=streams)


def _build_host_info() -> dict[str, Any]:
    return host_info()


def _host_block(runner: RunnerSpec, metadata: dict[str, Any]) -> dict[str, Any]:
    """``host`` for a ``nova capture`` run: the measured host, which runner ran
    the workload, and the scheduler job it ran in (ADR-0307).

    For ``--runner slurm`` the job is the one ``sbatch`` created, so it replaces
    any ``host.slurm`` read from this process's environment, which would
    describe the allocation ``nova`` was started in, not the submitted job.
    """
    host = _build_host_info()
    host["runner"] = runner_context(runner.name, metadata)
    if runner.name == "slurm":
        submitted = slurm_context_from_runner(metadata)
        if submitted is not None:
            host["slurm"] = submitted
        else:
            host.pop("slurm", None)
    return host


def _capture_surface(
    runner: RunnerSpec,
    metadata: dict[str, Any],
    hooks: tuple[str, ...] | None,
    *,
    started: bool,
    calls_recorded: bool,
) -> dict[str, str]:
    """``metadata`` entries for which hooks were active (*hooks*, as the workload's
    processes reported them) and what this run is known not to have captured.

    Without them a runner that cannot capture leaves a capsule whose zero call
    counts read as "no calls" (ADR-0272). Only fixed strings cross into the
    manifest; a runner's own error text stays out of it.
    """
    gaps: dict[str, str] = {}
    reason = getattr(runner, "wire_capture_gap", None)
    if isinstance(reason, str):
        gaps["wire_capture"] = "unavailable"
        gaps["wire_capture_reason"] = reason
    elif started:  # a workload that never ran made no call: nothing to explain
        gaps.update(wire_capture_metadata(hooks, calls_recorded=calls_recorded))
    sync = metadata.get("capsule_sync")
    if sync in ("failed", "damaged"):
        gaps["in_pod_capsule_sync"] = sync
    if metadata.get("output_capture") == "incomplete":
        gaps["workload_output"] = "incomplete"
        gaps["incomplete_streams"] = ",".join(_incomplete_streams(metadata))
    return gaps


@dataclass
class CaptureResult:
    """What :meth:`CaptureOrchestrator.run` hands back to its caller.

    ``runner_status`` and ``runner_error`` are carried through from
    :class:`~novafabric.runners.RunnerJobResult` because the exit code alone
    cannot distinguish *the workload ran and failed* from *the workload never
    started*: a local command that does not exist and a program that genuinely
    ``exit 127``s are both ``exit_code=127``.  Only ``runner_status ==
    "failed_setup"`` identifies the former, and every runner sets it.

    Both are optional so that a caller constructing a ``CaptureResult``
    directly keeps working; ``None`` means "the runner did not say", not
    "completed".
    """

    run_id: str
    capsule_dir: Path
    exit_code: int
    runner_status: str | None = None
    runner_error: str | None = None
    #: Whether the capsule was sealed; ``None`` when finalization never ran.
    sealed: bool | None = None
    #: Why a capsule that could have been sealed was not (the manifest gate, a
    #: failed seal). ``None`` when it was sealed or sealing is not configured.
    unsealed_reason: str | None = None
    #: The capsule's ``replayability.json``; ``None`` when none was written.
    replayability: dict[str, Any] | None = None
    #: Spans written to ``otel-genai-spans.json`` (``emit_otel_genai``); ``None``
    #: when emission was not requested or failed.
    otel_genai_span_count: int | None = None
    #: Lines of the record streams that could not be read and so have no span there.
    otel_genai_skipped_lines: int = 0
    #: ``False`` when the capsule directory was replaced or removed while the workload
    #: ran: no manifest was written into it.
    capsule_written: bool = True
    #: The streams that may lack output (``metadata.incomplete_streams``).
    incomplete_streams: tuple[str, ...] = ()

    @property
    def output_incomplete(self) -> bool:
        return bool(self.incomplete_streams)

    @property
    def stdout_incomplete(self) -> bool:
        return "stdout" in self.incomplete_streams


class AssetStatusCheckError(Exception):
    """Raised when an asset fails the --require-asset-status pre-flight check."""


class CapsuleDirectoryError(Exception):
    """The capsule output directory could not be created or written.

    A full disk, a read-only mount, a missing parent and a permission denial are
    all *routine* operational conditions on the machines NovaFabric runs on --
    an HPC scratch filesystem hitting quota mid-campaign is the ordinary case,
    not the exotic one. Before this existed they surfaced as a raw 37-to-83 line
    traceback ending in ``OSError: [Errno 28] No space left on device`` (B11),
    which states the errno but not which directory NovaFabric chose, why it
    chose it, or what the operator should do next.
    """


def check_asset_status(
    asset_ref: str,
    require_statuses: list[str] | None,
    warn_statuses: list[str] | None,
    require_registered: bool,
    db_path: Path | None = None,
) -> None:
    """Pre-flight asset status check for nova capture.

    Args:
        asset_ref: Asset reference in ``name@version`` format (or bare ``name``).
        require_statuses: If given, the asset's status must be in this set.
            Raises :class:`AssetStatusCheckError` if not.
        warn_statuses: If given, emit a structured log warning if the asset's
            status is in this set (does not block).
        require_registered: If ``True``, raise :class:`AssetStatusCheckError`
            when the asset is not in the registry.  Default behaviour is to
            warn only.
        db_path: Override the registry DB path.

    Raises:
        AssetStatusCheckError: Hard block — asset status does not match the
            required set, or asset is not registered and *require_registered*
            is ``True``.
    """
    import logging as _logging

    _log = _logging.getLogger(__name__)

    # Lazily import registry helpers to avoid a mandatory dependency at module
    # import time (keeps the orchestrator usable without a registry DB).
    try:
        from novafabric.registry.service import (
            AssetNotFoundError,
            get_asset,
            latest_selector_note,
        )
    except ImportError as exc:
        _log.warning(
            "novafabric.registry not importable — skipping asset status check: %s",
            exc,
        )
        return

    # Parse name / version from the ref.
    if "@" in asset_ref:
        name, version = asset_ref.rsplit("@", 1)
    else:
        name, version = asset_ref, None

    try:
        asset = get_asset(name, version, db_path=db_path)
    except AssetNotFoundError:
        if require_registered:
            raise AssetStatusCheckError(
                f"Asset '{asset_ref}' is not registered. "
                "Remove --require-registered to allow unregistered assets."
            )
        _log.warning(
            "[novafabric] Asset '%s' is not registered in the registry.%s",
            asset_ref,
            ""
            if require_statuses is None
            else f" The required status ({', '.join(require_statuses)}) was NOT enforced "
            "and the capture continues; add --require-registered to refuse an "
            "unregistered asset.",
        )
        return

    note = latest_selector_note(name, version, asset["version"], db_path=db_path)
    if note:
        _log.warning("%s", note)

    current_status: str = asset["status"]

    # Warn-if check (non-blocking).
    if warn_statuses and current_status in warn_statuses:
        _log.warning(
            "Asset '%s' has status '%s' which matches --warn-if-asset-status set %r",
            asset_ref,
            current_status,
            warn_statuses,
        )

    # Require check (hard block).
    if require_statuses is not None and current_status not in require_statuses:
        raise AssetStatusCheckError(
            f"Asset '{asset_ref}' has status '{current_status}', "
            f"which is not in the required set {require_statuses!r}. "
            "Promote the asset first or update --require-asset-status."
        )


class CaptureOrchestrator:
    """Capture a command as a Run Capsule: the engine behind ``nova capture``.

    The target program is not modified; capture hooks reach it through
    ``sitecustomize`` on ``PYTHONPATH``. A capsule is written whether the
    workload succeeds or fails.

    Args:
        base_dir: Capsule store; each run writes ``<base_dir>/<run_id>/``.
            Defaults to ``./.novafabric/runs`` under the current directory (the
            CLI passes its own capsule store instead).
        runner: Where the workload runs (a ``RunnerSpec``); ``None`` runs it
            locally.
        pii_gate: Optional PII gate; with *legal_hold* it writes a redacted copy
            of the manifest to ``<base_dir>/../legal_hold/<run_id>/``.
        legal_hold: Enable that legal-hold copy (needs *pii_gate*).
        mark_provenance: Write a C2PA synthetic-content manifest into the capsule
            before sealing (``--mark-provenance``).
        fast_emit: Install hooks only when the workload imports their SDK
            (``--fast-emit``).
        emit_spool: Also write run-boundary events to the spool
            (``--emit-spool``); *spool_dir* overrides its location.
        spool_dir: Spool directory for *emit_spool*.
        masking_pipeline: Optional PII masking pipeline run after the built-in
            secret scanner.
        capture_media: Store multimodal media bytes, not only their digests
            (``--capture-media``).
        emit_otel_genai: Write OTel GenAI spans to ``otel-genai-spans.json``
            before sealing, so the seal covers them (``--emit-otel-genai``).
        otel_capture_content: With *emit_otel_genai*, include redacted request
            messages in the spans (``--capture-content``).

    Raises:
        CapsuleDirectoryError: *base_dir* cannot be created. No workload has
            started.
    """

    def __init__(
        self,
        base_dir: Path | None = None,
        runner: RunnerSpec | None = None,
        pii_gate: Any | None = None,
        legal_hold: bool = False,
        mark_provenance: bool = False,
        fast_emit: bool = False,
        emit_spool: bool = False,
        spool_dir: Path | None = None,
        masking_pipeline: Any | None = None,
        capture_media: bool = False,
        emit_otel_genai: bool = False,
        otel_capture_content: bool = False,
        maskers_resolved: bool = False,
    ) -> None:
        # As named, for messages and the result; absolute for every read, write and
        # child process, whose working directory need not be this one.
        self._named_base_dir = base_dir or (Path.cwd() / ".novafabric" / "runs")
        self._base_dir = absolute_path(self._named_base_dir)
        _chosen = "the -o/--output directory" if base_dir else "the default capsule directory"
        try:
            self._named_base_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # B11: a full disk / read-only mount / missing parent is routine.
            # Name the path, say it was NovaFabric's choice and not the
            # workload's, and give the operator the next move -- the workload
            # has not started yet, so nothing is half-captured.
            home_hint = unwritable_home_hint(exc, self._named_base_dir)
            if home_hint:
                _chosen = "the capsule directory"
            raise CapsuleDirectoryError(
                f"cannot create {_chosen} {self._named_base_dir}: "
                f"{exc.strerror or exc} (errno {exc.errno}). "
                f"The workload was not started. "
                + (
                    home_hint
                    or "Free space, fix the permissions, "
                    "or choose another location with `-o <dir>`."
                )
            ) from exc
        # ADR-0025: orchestrator depends only on the RunnerSpec protocol;
        # default to LocalRunner to preserve v0.5.x behavior.
        self._runner: RunnerSpec = runner if runner is not None else LocalRunner()
        # cap-001: PII detection gate (OQ-01 unresolved → legal-hold mode only)
        self._pii_gate = pii_gate
        self._legal_hold = legal_hold
        # ADR-0074: opt-in C2PA synthetic-content provenance marking at capture
        # time (EU AI Act Art.50). Writes c2pa-manifest.json into the capsule
        # before sealing so the disclosure is covered by the NovaSeal signature.
        self._mark_provenance = mark_provenance
        # ADR-0135 (experimental): opt-in pluggable PII masking pipeline. Runs
        # after the built-in ADR-0009 scanner (which is never disabled) and
        # before the capsule is finalized; every mask/failure is recorded in
        # redaction-proof.json (masker_findings[]/masker_errors[]). Fail-closed
        # on secrets, fail-safe for the workload: a masker error redacts the
        # field and never blocks capture. None ⇒ exact ADR-0009 behavior.
        self._masking_pipeline = masking_pipeline
        # True: the caller looked up the project's maskers, so a ``None`` pipeline
        # means none apply, and recovery need not ask the directory it is run from.
        self._maskers_resolved = maskers_resolved
        # ADR-0092 slice B: opt-in import-deferred hook install in the workload
        # subprocess (--fast-emit). Avoids importing unused SDKs at startup just
        # to patch them; honored by the sitecustomize loader via the
        # NOVAFABRIC_FAST_EMIT env var set in run().
        self._fast_emit = fast_emit
        # ADR-0092 slice C (C0): opt-in capture→spool emission. When on, the
        # orchestrator writes run-boundary EventEnvelope v1 records to the spool
        # so the resident drain can forward them to the collector tier. Off by
        # default — local capture is unaffected. Edge stays keyless (hub-sign,
        # OQ-C-1): no signing happens here.
        self._emit_spool = emit_spool
        self._spool_dir = spool_dir
        # ADR-0125 D2: opt-in byte capture for multimodal message parts
        # (--capture-media). Default off: MediaPart records reference metadata
        # only (content_hash + byte_size), per ADR-0021 §4 privacy-by-default.
        self._capture_media = capture_media
        # NF-032/033 (ADR-0098): opt-in OTel GenAI spans, written inside the
        # capsule before finalization so they are scanned and sealed like any
        # other evidence file.
        self._emit_otel_genai = emit_otel_genai
        self._otel_capture_content = otel_capture_content

    @with_capsule_root_pins
    @with_process_recorder_scope
    @guard_finalisation
    def run(
        self,
        command: list[str],
        runner_options: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        asset_ref: str | None = None,
        require_asset_statuses: list[str] | None = None,
        warn_if_asset_statuses: list[str] | None = None,
        require_registered: bool = False,
        registry_db_path: Path | None = None,
        environment: str | None = None,
        experiment: str | None = None,
        variant: str | None = None,
        variant_label: str | None = None,
        variant_source: str | None = None,
        variant_assigned_at: str | None = None,
        session_id: str | None = None,
        session_sequence: int | None = None,
        before_seal: Callable[[Path], None] | None = None,
        system_id: str | None = None,
    ) -> CaptureResult:
        """Run *command* under capture and write its capsule.

        Every parameter after *command* is optional and mirrors a ``nova
        capture`` flag: *runner_options* (``--runner-option``, passed to the
        runner uninterpreted), *timeout_s* (``--timeout``; ``None`` uses the
        runner's default), the asset-status pre-flight (*asset_ref*,
        *require_asset_statuses*, *warn_if_asset_statuses*,
        *require_registered*, *registry_db_path*), the deployment-environment
        tag (*environment*), the declared system identifier (*system_id*), the
        variant attribution (*experiment*, *variant*,
        *variant_label*, *variant_source*, *variant_assigned_at*) and the session
        back-reference (*session_id*, *session_sequence*).

        *before_seal* is called with the capsule directory once the workload's
        evidence is written, for a file the caller adds: it is scanned and
        covered by the seal like any other, which a later write would not be.

        A workload that fails is not an exception: the capsule records
        ``status: failure`` and the result carries the exit code.

        Raises:
            AssetStatusCheckError: an asset-status check the caller opted into
                failed. Raised before anything is written.
            ValueError: an explicit environment, system, variant or session value is
                invalid (a ``ValueError`` subclass). Raised before anything is
                written.
            KeyboardInterrupt, SystemExit: re-raised from the run; when the
                runner reports that it stopped the workload, the capsule is
                first finalised as ``aborted``.
        """
        # ------------------------------------------------------------------
        # C-1.5: Pre-flight asset status check — must happen BEFORE anything
        # is written to disk.  Never blocks by default; only blocks when the
        # caller has explicitly opted into enforcement.
        # ------------------------------------------------------------------
        if asset_ref and (
            require_asset_statuses is not None
            or warn_if_asset_statuses is not None
            or require_registered
        ):
            check_asset_status(
                asset_ref=asset_ref,
                require_statuses=require_asset_statuses,
                warn_statuses=warn_if_asset_statuses,
                require_registered=require_registered,
                db_path=registry_db_path,
            )

        # ADR-0126: resolve the deployment-environment tag pre-flight (CLI flag
        # > NOVAFABRIC_ENVIRONMENT env var; explicit sources only — never
        # inferred). An invalid explicit value raises here, BEFORE anything is
        # written to disk; if no source supplies a value the fields stay absent.
        deployment_env = resolve_deployment_environment(cli_value=environment)
        if deployment_env is not None:
            _warn = unconventional_warning(deployment_env.value)
            if _warn is not None:
                import logging as _logging
                _logging.getLogger(__name__).warning(_warn)

        # Declared system identifier: resolved pre-flight, like the environment tag.
        system = resolve_system_id(cli_value=system_id)

        # ADR-0116: resolve the variant attribution pre-flight (CLI flags >
        # NOVAFABRIC_VARIANT* env vars; record-only — every field is copied
        # verbatim, never derived or defaulted). An incomplete/invalid explicit
        # block raises here, BEFORE anything is written to disk; if no source
        # supplies a block the manifest stays unchanged.
        variant_attr = resolve_variant_attribution(
            cli_values={
                "experiment_id": experiment,
                "variant_id": variant,
                "variant_label": variant_label,
                "assignment_source": variant_source,
                "assigned_at": variant_assigned_at,
            }
        )

        # ADR-0122: resolve the session back-reference pre-flight (CLI flags >
        # NOVAFABRIC_SESSION_ID / NOVAFABRIC_SESSION_SEQUENCE env vars; explicit
        # sources only — never inferred). An invalid explicit value raises here,
        # BEFORE anything is written to disk; if no source supplies a value the
        # fields stay absent (a standalone run — today's behavior).
        session_membership = resolve_session_membership(
            cli_session_id=session_id, cli_sequence=session_sequence
        )

        # Read before the workload runs: it may remove or rename this directory.
        cwd = Path.cwd()
        # Opt-in, and None unless it is certain. Here and not at the end, because the
        # workload can commit or edit; and before this run's own files can count.
        git = git_context(cwd)

        run_id = new_ulid()
        root_span_id = new_span_id()
        created_at = _now()
        t0 = time.monotonic()

        # A killed earlier run is only named here, never rewritten (nova doctor --recover).
        try:
            from novafabric.capture.recover import warning_for

            _waiting = warning_for(self._base_dir)
            if _waiting:
                import sys as _sys

                print(f"[novafabric] ⚠ {_waiting}", file=_sys.stderr)
        except Exception:  # noqa: BLE001 -- a warning never stops a capture
            pass

        # Owner-only while unfinished, when the workload runs as this user (the local
        # runner); a container may run as another user and needs the directory as it is.
        writer = CapsuleWriter(
            run_id=run_id,
            base_dir=self._base_dir,
            private=bool(getattr(self._runner, "same_user", False)),
            masked=self._masking_pipeline is not None,
            no_maskers=self._maskers_resolved and self._masking_pipeline is None,
        )
        writer.open()
        capsule_dir = writer.capsule_dir

        # --- Event recorder (file_events / network_events / human_approvals) ---
        # Set module-level singleton so wire-level hooks can call
        # get_current_recorder() without holding a reference to the orchestrator.
        # install_process_recorder: released when run() exits by any path, an
        # exception included (process_recorder_scope), not only at the end below.
        from novafabric.capture.event_recorder import (
            EventRecorder,
            clear_current_recorder,
            install_process_recorder,
        )
        _event_recorder = EventRecorder(
            capsule_dir=capsule_dir,
            run_id=run_id,
            capsule_id=run_id,
            content_policy=writer.content_policy,
        )
        install_process_recorder(_event_recorder)

        # --- ADR-0092 slice C (C0): capture→spool emission (opt-in) ---
        _spool_sink = None
        _spool_agent_id = asset_ref or Path(command[0]).name or "nova-capture"
        if self._emit_spool:
            try:
                from novafabric._paths import spool_dir as _default_spool_dir
                from novafabric.capture.spool_sink import SpoolSink

                _spool_sink = SpoolSink(self._spool_dir or _default_spool_dir())
                # Read the NOVAFABRIC_* contract vars directly (not via
                # capsule.env_contract.read_env(), which synthesizes its own
                # random placeholder global_run_id when unset — calling it a
                # second time here, independently of CapsuleWriter's own
                # read_env() call, would desync the two). Falling back to
                # run_id matches the schema's own documented invariant
                # (global_run_id == run_id for STANDALONE/PARENT capsules).
                _spool_sink.emit_event(
                    event_type="RunStarted",
                    run_id=run_id,
                    agent_id=_spool_agent_id,
                    global_run_id=os.environ.get("NOVAFABRIC_GLOBAL_RUN_ID") or run_id,
                    parent_run_id=os.environ.get("NOVAFABRIC_PARENT_RUN_ID") or None,
                )
            except Exception as exc:  # noqa: BLE001 -- fail-open: never block the run
                _spool_sink = None
                # The type only: the message may quote configuration or payload.
                error_type = type(exc).__name__
                logger.warning(
                    "capture fail-open: spool emission could not start (%s) and is "
                    "disabled for this run; the workload continues — see "
                    "capture-health.json",
                    error_type,
                    extra={
                        "nova_event": "capture.emitter_disabled",
                        "stream": "spool",
                        "error_type": error_type,
                    },
                )
                _event_recorder.note_disabled_emitter("spool", error_type)

        # Hot-path optimization (v0.6.8 / benchmark finding): skip
        # OpenLineage event construction entirely when no transport is
        # configured. Building the event was ~tens of ms; the env-var
        # probe is microseconds.
        _ol_start_timed_out = False
        try:
            from novafabric.lineage._ol_transport import (
                emit_if_configured,
                is_configured,
            )
            if is_configured():
                from novafabric.lineage._openlineage import build_start_event
                _ol_start_timed_out = emit_if_configured([build_start_event(
                    run_id,
                    [redact_secrets_in_text(a) for a in mask_secret_flag_values(command)],
                    created_at,
                )])
        except Exception as _ol_exc:
            import sys as _sys
            print(f"[novafabric] ⚠ OpenLineage START failed: {_ol_exc}", file=_sys.stderr)

        # Build env for the runner — same vars the previous inline subprocess
        # path used (NOVAFABRIC_CAPSULE_DIR + NOVAFABRIC_SPAN_ID); the runner
        # is responsible for adding PYTHONPATH for the sitecustomize loader.
        runner_env = dict(os.environ)
        runner_env.pop("NOVAFABRIC_CAPSULE_DIR_AS_NAMED", None)  # an outer capture's
        # A container's paths are its own; everywhere else the workload and its
        # children must find the same files from any directory.
        if getattr(self._runner, "name", None) not in ("docker", "kubernetes"):
            absolute_path_env(runner_env)
            if not self._named_base_dir.is_absolute():
                runner_env["NOVAFABRIC_CAPSULE_DIR_AS_NAMED"] = str(self._named_base_dir / run_id)
        runner_env["NOVAFABRIC_CAPSULE_DIR"] = str(capsule_dir)
        runner_env["NOVAFABRIC_SPAN_ID"] = root_span_id
        if self._fast_emit:
            runner_env["NOVAFABRIC_FAST_EMIT"] = "1"
        if self._capture_media:
            # ADR-0125 D2: enable media byte capture in the workload
            # subprocess, where the hooks (and CapsuleWriter funnel) run.
            runner_env["NOVAFABRIC_CAPTURE_MEDIA"] = "1"

        # Hot-path optimization (v0.6.8 / benchmark finding): the env-lock
        # capture (importlib.metadata walk over installed packages) costs
        # ~50 ms per invocation and is independent of the workload.
        # Run it in a worker thread alongside the subprocess so its cost
        # overlaps with the workload's wall-clock instead of stacking on
        # top of it. The subprocess typically dominates (≥ 50 ms for any
        # real workload), so the env-lock cost is fully hidden.
        from concurrent.futures import ThreadPoolExecutor
        env_executor = ThreadPoolExecutor(max_workers=1)
        env_future = env_executor.submit(
            capture_environment, created_at=created_at, run_id=run_id,
        )

        # Review capture-runners-03: an interruption (Ctrl-C, a forwarded SIGTERM)
        # used to end the capture here, leaving the streams the workload wrote
        # unscanned and the capsule without capsule.yaml. A runner that has
        # stopped its workload attaches what it collected to the interruption;
        # the capsule is then finalised as ``aborted`` on the normal path below,
        # and the same interruption is re-raised at the end.
        interruption: BaseException | None = None
        # The runner notes here how each output stream ends (capture/_output_tail.py).
        with watch_output(
            command, _extra_env(runner_options),
            whole_lines=self._masking_pipeline is not None,
        ) as output_watch:
            try:
                runner_result = self._runner.run(RunnerJobSpec(
                    run_id=run_id,
                    command=command,
                    capsule_dir=capsule_dir,
                    env=runner_env,
                    runner_options=runner_options,
                    timeout_s=timeout_s,
                    inherit_fds=(writer.lock_fd,) if writer.lock_fd is not None else (),
                ))
            except (KeyboardInterrupt, SystemExit) as exc:
                stopped = interrupted_result(exc)
                if stopped is None:  # the workload may still be running: do not finalise
                    env_executor.shutdown(wait=False)
                    raise
                runner_result, interruption = stopped, exc
        defer_signals()
        exit_code = runner_result.exit_code
        stdout_bytes = runner_result.stdout
        stderr_bytes = runner_result.stderr

        finished_at = _now()
        duration_ms = int((time.monotonic() - t0) * 1000)
        # The schema's ``aborted``: stopped before it could finish. A negative code
        # is a local signal death; a runner reports its own kills and deadlines,
        # and a job whose end nobody recorded, with ``runner_status``.
        if (
            interruption is not None
            or exit_code < 0
            or runner_result.runner_status in ("killed", "timeout", "unknown")
        ):
            status = "aborted"
        else:
            status = "success" if exit_code == 0 else "failure"

        # Part of a value at the end of a stream matches no rule. It is noted now and
        # removed after every stage has seen the stream as it was. 137 and 143 are how
        # a shell or ``docker run`` says a signal ended the workload.
        outputs = {"stdout": stdout_bytes, "stderr": stderr_bytes}
        partial_tails = output_watch.partial_tails(
            outputs, stopped=status == "aborted" or exit_code in (137, 143)
        )
        for stream, (_end, length) in partial_tails.items():
            _record_removed_tail(runner_result.runner_metadata, stream, length)

        # The workload has run, so the capsule directory is untrusted input from
        # here on (a container runner bind-mounts it). Before any host-side read
        # or write, remove and record whatever it planted at a capsule-managed
        # path -- a link, FIFO, device, a stray .seal/ -- never following it
        # (capture/tamper.py). Every later read and write is no-follow as well.
        # A workload that renamed its own directory also renamed a relative store.
        capsule_dir = writer.follow_renamed_store(self._named_base_dir)
        _event_recorder.move_to(capsule_dir)
        tamper = inspect_capsule_after_workload(capsule_dir, expected_root=writer.root_identity)
        if tamper.tampered:
            print(tamper_message(tamper), file=sys.stderr)
        if tamper.root_replaced:
            # The capsule path no longer names the directory we created: writing
            # anything would follow the workload's redirect. Fail open (ADR-0021):
            # the workload's exit code stands, and nothing more is written.
            env_executor.shutdown(wait=False)
            clear_current_recorder(_event_recorder)
            if _spool_sink is not None:
                _spool_sink.close()
            if interruption is not None:
                raise interruption
            return CaptureResult(
                run_id=run_id,
                capsule_dir=self._named_base_dir / run_id,
                exit_code=exit_code,
                runner_status=runner_result.runner_status,
                runner_error=runner_result.runner_error,
                capsule_written=False,
            )
        # A process the workload left running could still swap the capsule
        # directory for a link after the sweep: pin it, so every later read or
        # write raises CapsuleRootChangedError instead of following it.
        if writer.root_identity is not None:
            pin_capsule_root(capsule_dir, writer.root_identity)
        capsule_to_protect(
            capsule_dir, run_id, exit_code, masked=self._masking_pipeline is not None
        )
        _event_recorder.record_tampered(tamper.health_entries())
        active_hooks = collect_active_hooks(capsule_dir)

        if stdout_bytes:
            writer.write_bytes("outputs/stdout.txt", stdout_bytes)
        if stderr_bytes:
            writer.write_bytes("outputs/stderr.txt", stderr_bytes)
        _write_file_effects(writer, capsule_dir, getattr(self._runner, "name", None), cwd)

        writer.append_trace_span({
            "span_id": root_span_id,
            "parent_span_id": None,
            "name": "novafabric.capture",
            "started_at": created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": "ok" if exit_code == 0 else "error",
            # The recorded copy: the manifest is masked where it is written, and the
            # pack scans this file, but only the flag says a password is one.
            "attributes": {
                "command": mask_secret_flag_values(command), "exit_code": exit_code,
            },
        })

        # Block on the parallel env-lock capture (started above). For a
        # workload longer than ~50 ms this is effectively free.
        env_lock = env_future.result()
        env_executor.shutdown(wait=False)
        writer.write_text("env.lock", dump_env_lock(env_lock))

        scanner = SecretScannerV0(capsule_dir=capsule_dir, run_id=run_id, all_streams=True)
        proof = record_tamper_in_proof(scanner.scan_and_redact(), tamper)
        # ADR-0135: operator-registered maskers run after the built-in scanner
        # (built-ins are never disabled) and before the proof is written, so no
        # raw value the maskers redact ever persists. They walk the same targets
        # the scanner walks (structured streams AND artifacts); the manifest and
        # lineage.jsonl, which do not exist yet, are masked where they are
        # produced (below). Absent pipeline ⇒ no masker_* arrays in the proof.
        # Counted first: a failed masking step withholds the streams, and the calls
        # still happened.
        model_call_count = count_logical_model_calls_in_file(
            capsule_dir / "model-calls.jsonl"
        )
        tool_calls_text = read_capsule_text_or_none(
            capsule_dir, "tool-calls.jsonl", operation="nova capture"
        )
        tool_call_count = count_tool_call_lines(split_lines(tool_calls_text or ""))
        if self._masking_pipeline is not None:
            from novafabric.masking._pipeline import run_or_withhold

            masker_findings, masker_errors = run_or_withhold(
                self._masking_pipeline, capsule_dir, run_id
            )
            proof["masker_findings"] = masker_findings
            proof["masker_errors"] = masker_errors
            proof = recompute_chain_hash(proof)
        # A stored media blob may just have been masked: its references follow,
        # before the manifest lists it.
        proof = settle_masked_media(capsule_dir, scanner, proof)
        # redaction-proof.json is written once, after the manifest and the
        # late-written files (lineage.jsonl) are scanned too — see below.

        writer.write_text("replay.yaml", _fast_yaml.dump(minimal_replay_policy()))

        working_dir = abbreviate_home(str(cwd), str(Path.home()))

        # ADR-0092 slice C (C0) + ADR-0220 follow-up: re-emit each locally-
        # captured model/tool call as a spool event so `nova kg ingest
        # --source nats` has real per-call data (previously only
        # RunStarted/RunCompleted/RunFailed were emitted). Fail-open.
        if _spool_sink is not None:
            from novafabric.capture.spool_sink import emit_call_events_from_capsule

            emit_call_events_from_capsule(
                _spool_sink,
                capsule_dir,
                run_id=run_id,
                agent_id=_spool_agent_id,
                global_run_id=os.environ.get("NOVAFABRIC_GLOBAL_RUN_ID") or run_id,
            )

        # ADR-0125: list every stored media blob as an output Artifact so its
        # content_hash is inside the sealed manifest (NovaSeal signing scope) —
        # post-hoc blob tampering is then detectable. Empty when no media blob
        # was captured (the pre-ADR-0125 manifest is byte-identical). Fail-open.
        media_artifacts: list[dict[str, Any]] = []
        try:
            from novafabric.capture.media import collect_media_artifacts
            media_artifacts = collect_media_artifacts(capsule_dir)
        except Exception:  # noqa: BLE001 — manifest build must never fail on media
            media_artifacts = []

        manifest: dict[str, Any] = {
            "schema_version": CAPSULE_SCHEMA_VERSION,
            "run_id": run_id,
            "created_at": created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": status,
            "command": command,
            "capture_mode": "cli-wrapper",
            "novafabric_version": _pkg_version("novafabric"),
            "working_directory": working_dir,
            "host": _host_block(self._runner, runner_result.runner_metadata),
            "environment_ref": "env.lock",
            "replay_policy_ref": "replay.yaml",
            "redaction_proof_ref": "redaction-proof.json",
            "trace_ref": "trace.jsonl",
            "trace_root_span_id": root_span_id,
            "model_calls_ref": "model-calls.jsonl",
            "tool_calls_ref": "tool-calls.jsonl",
            "assets_ref": "assets.jsonl",
            # Event streams (v0.16.0) — only referenced when the recorder
            # actually wrote them, so consumers can rely on the ref existing.
            **_event_stream_refs(capsule_dir),
            "inputs": [],
            "outputs": media_artifacts,
            "model_call_count": model_call_count,
            "tool_call_count": tool_call_count,
            "mutating_tool_count": 0,
            "exit_code": exit_code,
        }
        surface = _capture_surface(
            self._runner, runner_result.runner_metadata, active_hooks,
            started=runner_result.runner_status != "failed_setup",
            calls_recorded=bool(model_call_count or tool_call_count),
        )
        if surface:
            manifest["metadata"] = surface
        # ADR-0126: additive optional deployment-context tag. Absent when no
        # explicit source supplied it — the manifest is byte-compatible with
        # pre-ADR-0126 capsules in that case.
        if deployment_env is not None:
            manifest["deployment_environment"] = deployment_env.value
            manifest["environment_source"] = deployment_env.source
        if system is not None:
            manifest["system_id"] = system
        if git is not None:
            manifest["git"] = git
        # ADR-0116: additive optional variant-attribution block (record-only —
        # which experiment/variant an EXTERNAL allocator had active). Absent
        # when no explicit source supplied it — the manifest is byte-compatible
        # with pre-ADR-0116 capsules in that case.
        if variant_attr is not None:
            manifest["variant"] = variant_attr.to_manifest_block()
        # ADR-0122: additive optional session back-reference (record-only —
        # the session.json manifest stays the authoritative ordered index).
        # Absent when no explicit source supplied it — the manifest is
        # byte-compatible with pre-ADR-0122 capsules in that case.
        if session_membership is not None:
            manifest["session_id"] = session_membership.session_id
            if session_membership.sequence is not None:
                manifest["sequence"] = session_membership.sequence
        # ADR-0132 D3: per-usage-type roll-up over the nova.usage blocks in
        # model-calls.jsonl. Pure sum; absent per-call fields are skipped
        # (absent != zero). The key itself is absent when no call reported a
        # usage breakdown — additive and optional.
        usage_totals = usage_totals_from_model_calls(capsule_dir / "model-calls.jsonl")
        if usage_totals is not None:
            manifest["usage_totals"] = usage_totals
        if status == "failure" and runner_result.runner_status == "failed_setup":
            # The workload never ran, so "Command exited with code 127" would
            # be a false statement in the evidence: nothing exited. Record the
            # runner's own reason under a distinct error kind (issue #69).
            # ``error.type`` is a free string in the schema — no schema change.
            manifest["error"] = {
                "type": "WorkloadNotStarted",
                "message": runner_result.runner_error
                or "the runner could not start the workload",
                "traceback_ref": None,
            }
        elif runner_result.runner_status == "timeout" and interruption is None:
            manifest["error"] = {
                "type": "Timeout",
                "message": runner_result.runner_error
                or "the workload exceeded its deadline",
                "traceback_ref": None,
            }
        elif runner_result.runner_status == "unknown" and interruption is None:
            manifest["error"] = {
                "type": "OutcomeUnknown",
                "message": runner_result.runner_error
                or "the runner could not tell how the workload ended",
                "traceback_ref": None,
            }
        elif status == "aborted" and interruption is None:
            manifest["error"] = {
                "type": "KilledBySignal",
                "message": runner_result.runner_error
                or f"Command was terminated by signal {-exit_code}",
                "traceback_ref": None,
            }
        elif status == "aborted":
            manifest["error"] = {
                "type": "WorkloadInterrupted",
                "message": runner_result.runner_error or "nova capture was interrupted",
                "traceback_ref": None,
            }
        elif status == "failure":
            manifest["error"] = {
                "type": "NonZeroExit",
                "message": f"Command exited with code {exit_code}",
                "traceback_ref": None,
            }

        # ADR-0074: reference the C2PA provenance marker in the manifest (so it
        # is covered by the NovaSeal signature) when live marking is enabled and
        # the run produced synthetic content (≥1 model call).
        if self._mark_provenance and model_call_count > 0:
            manifest["content_provenance_ref"] = "c2pa-manifest.json"
        # A tampered capsule says so in the signed manifest; verify/validate fail it.
        record_tamper_in_manifest(manifest, tamper)

        # ADR-0009: the manifest carries the raw argv, so it is redacted (built-in
        # rules, ADR-0135 maskers, built-in rules again) before it is ever written
        # and before it becomes the signed seal payload — capture/finalize.py.
        manifest, proof = write_redacted_manifest(
            manifest, scanner=scanner, proof=proof, writer=writer, run_id=run_id,
            masking_pipeline=self._masking_pipeline,
        )

        # ADR-0074: write the C2PA synthetic-content provenance marker now —
        # after capsule.yaml exists (the exporter reads it) and before sealing,
        # so the EU AI Act Art.50 disclosure is part of the sealed evidence.
        if self._mark_provenance and model_call_count > 0:
            _mark_content_provenance(capsule_dir)

        # NF-032/033: the OTel GenAI spans are derived from capsule.yaml and the
        # call streams, all final by now. Written before finalization, so the
        # residual pass scans them and evidence_digests binds them to the seal.
        otel_span_count: int | None = None
        otel_skipped: dict[str, int] = {}
        if self._emit_otel_genai:
            otel_span_count = _emit_otel_genai_spans(
                capsule_dir, capture_content=self._otel_capture_content,
                skipped=otel_skipped,
            )

        # --- PII Detection Gate (cap-001 — OQ-01 unresolved, legal-hold mode) ---
        # If a PIIDetectionGate is configured, scan the manifest before sealing.
        # LEGAL-HOLD MODE: redacted capsules go to legal_hold/ staging, NOT sealed.
        # PIIScanError aborts with non-zero exit (fail-closed).
        if self._pii_gate is not None:
            import sys as _sys
            if self._legal_hold:
                try:
                    from novafabric.compliance.pii.gate import PIIScanError
                    pii_result = self._pii_gate.scan(
                        payload=manifest,
                        capsule_id=run_id,
                        subject_id="capsule_manifest",
                    )
                    if pii_result.redacted_count > 0:
                        # Write redacted manifest to legal_hold staging only.
                        legal_hold_dir = (
                            self._named_base_dir.parent / "legal_hold" / run_id
                        )
                        legal_hold_dir.mkdir(parents=True, exist_ok=True)
                        import yaml as _yaml
                        (legal_hold_dir / "capsule.yaml").write_text(
                            _yaml.dump(pii_result.payload, allow_unicode=True)
                        )
                        (legal_hold_dir / "redaction-manifest.json").write_text(
                            pii_result.manifest.model_dump_json(indent=2)
                        )
                        print(
                            f"[novafabric] PII gate: {pii_result.redacted_count} spans "
                            f"redacted → staged at {legal_hold_dir} (legal-hold mode)",
                            file=_sys.stderr,
                        )
                except PIIScanError as _pii_exc:
                    print(f"[novafabric] ✗ PII scan failed: {_pii_exc}", file=_sys.stderr)
                    raise SystemExit(3) from _pii_exc
            else:
                print(
                    "[novafabric] PII gate is active but --legal-hold was not passed. "
                    "Skipping PII scan (OQ-01 unresolved — legal-hold mode required).",
                    file=_sys.stderr,
                )

        # Capture-health (fail-open capture loss as evidence) is written by the
        # shared path immediately before the residual pass, so it is scanned and
        # bound like every other evidence file — not left unbound after the seal (#10).
        _health_seen: list[dict[str, int]] = []

        def _write_capture_health() -> None:
            # M14: the workload's hooks ran in its own process, on its own
            # recorder; fold the counts it handed off at exit into ours first.
            from novafabric.capture.workload_health import merge_workload_drops

            merge_workload_drops(capsule_dir, _event_recorder)
            collect_active_hooks(capsule_dir)  # a late report is evidence of nothing here
            _health_seen.append(_event_recorder.drop_counts)
            writer.health_unwritten = _event_recorder.finalize_health()

        def _write_late_evidence() -> None:
            _write_capture_health()
            if before_seal is not None:
                before_seal(capsule_dir)

        # Lineage (ADR-0251 §6), late scans, ADR-0009 residual pass, the proof,
        # ADR-0251 evidence_digests, the fail-closed manifest gate and the opt-in
        # NovaSeal — one path shared with adapter and @agent capsules.
        finalized = finalize_capsule(
            capsule_dir, manifest, run_id=run_id, writer=writer, scanner=scanner,
            proof=proof, masking_pipeline=self._masking_pipeline,
            before_residual=_write_late_evidence,
            after_residual=lambda done: remove_partial_tails(
                capsule_dir, done, outputs, partial_tails
            ),
            digests=_evidence_digests, seal=_seal_capsule,
        )
        manifest = finalized.manifest
        if finalized.unsealed_reason is not None:
            # Review capture-runners-21: the capsule says why it is not sealed, as
            # adapter and @agent capsules do (metadata.finalization_error).
            try:
                manifest = record_unsealed(
                    capsule_dir, manifest, writer, finalized.unsealed_reason
                )
            except Exception:  # noqa: BLE001 — the disk itself may be the failure
                logger.exception("could not record why capsule %s is unsealed", run_id)
        _health_drops = _health_seen[0] if _health_seen else {}

        # Hot-path optimization (v0.6.8): same is_configured() short-
        # circuit as the START event above.
        try:
            from novafabric.lineage._ol_transport import (
                HTTP_DEADLINE_AFTER_TIMEOUT_S,
                emit_if_configured,
                is_configured,
            )
            if is_configured():
                from novafabric.lineage._openlineage import (
                    build_complete_event,
                    skipped_lines_note,
                )
                _ol_skipped: dict[str, int] = {}
                # START already waited out a full deadline: do not wait that long again.
                _ol_wait = (
                    {"deadline_s": HTTP_DEADLINE_AFTER_TIMEOUT_S} if _ol_start_timed_out else {}
                )
                emit_if_configured([build_complete_event(
                    run_id, manifest["command"], capsule_dir, exit_code, finished_at,
                    created_at, skipped=_ol_skipped,
                )], **_ol_wait)
                if _ol_note := skipped_lines_note(_ol_skipped):
                    print(f"[novafabric] ⚠ {_ol_note}", file=sys.stderr)
        except Exception as _ol_exc:
            import sys as _sys
            print(f"[novafabric] ⚠ OpenLineage COMPLETE failed: {_ol_exc}", file=_sys.stderr)

        # capture-health.json was written before the digest map so it is bound;
        # a drop after that point cannot be added without breaking the seal, so
        # it is reported here instead of being lost silently.
        if _event_recorder.drop_counts != _health_drops:
            logger.warning(
                "capture fail-open: events dropped after the evidence digests were "
                "computed (run %s); they are not counted in capture-health.json",
                run_id,
            )

        # Clear the module-level recorder singleton now that the run is done —
        # but only if it is still ours. An unconditional clear here would blank
        # the recorder of any capture that started while this one was running,
        # and record.py drops events on a None recorder silently.
        clear_current_recorder(_event_recorder)

        # ADR-0092 slice C (C0): close the run on the spool. Fail-open.
        if _spool_sink is not None:
            try:
                _spool_sink.emit_event(
                    event_type="RunCompleted" if exit_code == 0 else "RunFailed",
                    run_id=run_id,
                    agent_id=_spool_agent_id,
                    global_run_id=os.environ.get("NOVAFABRIC_GLOBAL_RUN_ID") or run_id,
                    payload={"exit_code": exit_code},
                )
            finally:
                _spool_sink.close()

        # --- ADR-0137: capsule.created lifecycle event (opt-in via
        # NOVA_EVENTS_*; NullSink no-op when unconfigured; fail-safe) ---
        try:
            from novafabric.events.emitter import emit_lifecycle_event

            emit_lifecycle_event(
                event_type="capsule.created",
                subject_kind="capsule",
                subject_ref=run_id,
                subject_digest=_sha256(
                    read_capsule_file(capsule_dir, "capsule.yaml", operation="nova capture")
                ),
                payload={
                    "status": status,
                    "exit_code": exit_code,
                    "duration_ms": duration_ms,
                    "model_call_count": model_call_count,
                    "tool_call_count": tool_call_count,
                },
                source="nova capture",
            )
        except Exception:  # noqa: BLE001 — emission must never block the run
            pass

        if interruption is not None:
            raise interruption  # finalised; now end the capture as interrupted
        return CaptureResult(
            run_id=run_id,
            capsule_dir=self._named_base_dir / run_id,
            exit_code=exit_code,
            runner_status=runner_result.runner_status,
            runner_error=runner_result.runner_error,
            sealed=finalized.sealed,
            unsealed_reason=finalized.unsealed_reason,
            replayability=finalized.replayability,
            otel_genai_span_count=otel_span_count,
            otel_genai_skipped_lines=sum(otel_skipped.values()),
            incomplete_streams=tuple(_incomplete_streams(runner_result.runner_metadata)),
        )


def _write_file_effects(
    writer: CapsuleWriter, capsule_dir: Path, runner_name: Any, cwd: Path
) -> None:
    """Fold the workload's file-write hand-offs into ``file-effects.json``.

    ADR-0321 amendment: replay compares these end-of-run digests with its own, so
    a repeated file side effect is a divergence. Digests are computed only for
    the local runner, whose paths name this filesystem. No record when no Python
    process was observed or the runner is not local. Fail-open: a failure here
    never fails the capture, and leaves no record (replay then lists file effects
    as unchecked: the verdict does not cover them).
    """
    try:
        from novafabric.capture.file_effects import (
            FILE_EFFECTS_REF,
            collect_file_effects,
            render_record,
        )

        local = runner_name == LocalRunner.name
        record = collect_file_effects(
            capsule_dir,
            cwd=cwd,
            home=Path.home(),
            # Another runner's paths name another filesystem: no record.
            digest=local,
        )
        if record is not None:
            writer.write_text(FILE_EFFECTS_REF, render_record(record))
        else:
            # Nothing was observed: a file the workload itself left at this name is
            # not a record (it would make replay compare against a forgery).
            try:
                os.unlink(capsule_dir / FILE_EFFECTS_REF)  # a link itself, never its target
            except FileNotFoundError:
                pass
    except Exception:  # noqa: BLE001 -- fail-open: never block capture
        logger.exception("novafabric: file effects were not recorded")


# ---------------------------------------------------------------------------
# NovaSeal integration (opt-in, non-blocking)
# ---------------------------------------------------------------------------

def _mark_content_provenance(capsule_dir: Path) -> None:
    """Write a C2PA synthetic-content provenance marker into *capsule_dir*.

    ADR-0074 / EU AI Act Art.50: emits ``c2pa-manifest.json`` containing the
    machine-readable ``c2pa.ai.generated: true`` disclosure for the model
    output recorded in this capsule.

    Non-blocking: any failure logs a warning and returns without raising —
    a provenance-marking failure must never fail the captured workload.
    """
    import sys as _sys
    try:
        import json as _json

        from novafabric.evidence.c2pa_exporter import C2PAManifestExporter

        doc = C2PAManifestExporter().build_manifest(capsule_dir)
        # Same bytes export_c2pa writes, but never through a planted link.
        replace_capsule_file(
            capsule_dir,
            "c2pa-manifest.json",
            _json.dumps(doc, indent=2).encode("utf-8"),
            operation="C2PA provenance marking",
        )
    except Exception as exc:
        print(
            f"[novafabric] ⚠ C2PA provenance marking failed (capsule is still valid): {exc}",
            file=_sys.stderr,
        )


#: The capsule file ``--emit-otel-genai`` writes (NF-032).
OTEL_GENAI_SPANS_REF = "otel-genai-spans.json"


def _emit_otel_genai_spans(
    capsule_dir: Path, *, capture_content: bool, skipped: dict[str, int] | None = None
) -> int | None:
    """Write ``otel-genai-spans.json`` into *capsule_dir*; return the span count.
    *skipped* gets the record lines left out, as :func:`emit_spans` counts them.

    Called before the capsule is finalized, so the file is covered by the residual
    secret pass and by ``evidence_digests`` (and therefore by the seal). Non-blocking:
    a failure prints a warning and returns ``None`` -- span emission must never fail
    the captured workload.
    """
    try:
        import json as _json

        from novafabric.otel.genai_emitter import emit_spans

        spans = emit_spans(
            capsule_dir, capture_content=capture_content, skipped=skipped
        )
        # Never through a link planted at the name (the capsule is untrusted).
        replace_capsule_file(
            capsule_dir,
            OTEL_GENAI_SPANS_REF,
            _json.dumps(spans, indent=2).encode("utf-8"),
            operation="nova capture --emit-otel-genai",
        )
    except Exception as exc:  # noqa: BLE001 -- emission never fails the capture
        print(
            f"[novafabric] ⚠ OTel GenAI span emission failed (capsule is still valid): {exc}",
            file=sys.stderr,
        )
        return None
    return len(spans)


# Re-exported under their historical names: callers and tests import them from
# here, and ``run`` passes them to ``finalize_capsule`` so a patch of this
# module's attribute still reaches the shared path.
_extend_masker_results = extend_masker_results
_evidence_digests = evidence_digests
_seal_capsule = seal_capsule
