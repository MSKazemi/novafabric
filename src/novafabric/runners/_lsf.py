"""IBM LSF (Load Sharing Facility) runner (ADR-0025 Runners.6).

Runs the captured workload as an LSF batch job via ``bsub``, polls
``bjobs`` for completion, and reads stdout/stderr from the job's
output files. The capsule directory MUST be on a filesystem shared
between the submit node and the compute node — typically the cluster's
home or scratch filesystem (NFS, GPFS, Spectrum Scale, etc.). The
runner does NOT rsync artifacts; it relies entirely on the shared FS.

This implementation follows the same pattern as :class:`SlurmRunner`:
1. Build an LSF job script in memory.
2. Submit it on ``bsub``'s stdin and parse the returned job ID. The script is
   never written to disk: it carries the operator's ``extra_env`` values, and
   the capsule dir is on a shared filesystem and is sealed into the capsule.
3. Poll ``bjobs -noheader <job_id>`` until the job enters a terminal state.
4. Read per-job stdout/stderr log files written by LSF.

Wire-level capture is enabled by the same sitecustomize injection used
by SlurmRunner: ``sitecustomize.py`` is materialized in the capsule dir
(shared FS) and picked up via PYTHONPATH at compute-node Python startup.

LSF job-state reference (``bjobs`` STAT column):
    RUN    — Currently running.
    PEND   — Pending (waiting for resources).
    DONE   — Exited with exit code 0. Terminal — success.
    EXIT   — Exited with non-zero exit code. Terminal — failure.
    USUSP  — Suspended by user.
    SSUSP  — Suspended by system.
    PSUSP  — Pending and suspended.
    WAIT   — Waiting for a pre-execution command to complete.
    ZOMBI  — Zombie job (should not occur in normal operation).
    UNKWN  — Unknown state (bjobs cannot communicate with sbatchd).

Unit tests use mocked subprocess so they pass without a live LSF cluster.
Live-cluster validation is a separate acceptance gate (see ROADMAP).
"""
from __future__ import annotations

import functools
import logging
import mmap
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from novafabric.capture.secrets import mask_secret_flag_values
from novafabric.runners._env import scheduler_submit_env, scrub_client_output, shell_safe_env
from novafabric.runners._local import _incomplete
from novafabric.runners._options import coerce_str_dict, directive_value
from novafabric.runners._poll import (
    INTERRUPT_SETTLE_INTERVAL_S,
    LOG_SETTLE_POLLS,
    NOT_RUN_ERROR,
    NOT_RUN_EXIT,
    UNKNOWN_STATE_LIMIT_S,
    cancel_after_deadline,
    cancel_on_interrupt,
    cancel_submit_on_interrupt,
    cancel_unconfirmed,
    command_not_run,
    enter_submit_dir,
    jittered_sleep,
    lsf_walltime_s,
    read_finished_logs,
    read_log_pair,
    wait_timeout_s,
)
from novafabric.runners._sitecustomize import HOOK_LOADER as _HOOK_LOADER
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

logger = logging.getLogger(__name__)


def _client_env() -> dict[str, str]:
    """Minimal environment for the scheduler's query and cancel commands (bjobs, bkill).

    The same rule as the submit command (ADR-0311), without ``extra_env``: these
    commands need the client's own variables, not the user's shell.
    """
    return scheduler_submit_env(os.environ, client_prefixes=("LSF_", "LSB_"))


# IBM's termination-reason keywords. These two mean the job never got to run.
_LSF_KILL_REASON = re.compile(r"\bTERM_[A-Z_]+")
_LSF_NOT_KILLS = frozenset({"TERM_CWD_NOTEXIST", "TERM_PRE_EXEC_FAIL"})

# LSF bjobs STAT values that indicate terminal states.
_LSF_TERMINAL_STATES = {"DONE", "EXIT", "ZOMBI"}
_LSF_SUCCESS_STATES = {"DONE"}

# bsub prints: "Job <12345> is submitted to queue <normal>."
_BSUB_JOBID_RE = re.compile(r"Job\s+<(\d+)>")

#: LSF job script template. All placeholders filled by LSFRunner.run().
#: The operator's ``extra_env`` comes first, so an ``extra_env`` PYTHONPATH ends up
#: behind the hook loader instead of replacing it.
_LSF_SCRIPT_TEMPLATE = """\
#!/bin/bash
#BSUB -J {job_name}
#BSUB -n {n_cores}
#BSUB -W {walltime}
#BSUB -q {queue}
#BSUB -o {log_dir}/stdout.%J.log
#BSUB -e {log_dir}/stderr.%J.log
#BSUB -rn
{resource_line}
# LSF need not create the `-e` file of a job that wrote no error. The job does, so
# that a missing one means lost output.
[ -z "$LSB_JOBID" ] || touch -- {log_dir_word}/stderr."$LSB_JOBID".log 2>/dev/null || true
{check_dir}
{extra_exports}# NovaFabric sitecustomize injection — enables wire-level capture on compute node
export PYTHONPATH={sitecustomize_dir}${{PYTHONPATH:+":$PYTHONPATH"}}
export NOVAFABRIC_CAPSULE_DIR={capsule_dir}
export NOVAFABRIC_SPAN_ID={span_id}
{command}
"""


class LSFRunner:
    """Run the captured workload as an IBM LSF batch job.

    Required ``runner_options``:

    - ``queue`` (str) — LSF queue to submit to (``-q``). Default: ``"normal"``.

    Optional ``runner_options``:

    - ``n_cores`` (int) — number of processor slots (``-n``). Default 1.
    - ``walltime`` (str) — wall-clock limit in ``H:MM`` format (``-W``).
      Default ``"1:00"``. If ``spec.timeout_s`` is set and ``walltime`` is
      not explicitly provided, the timeout is converted to ``H:MM`` automatically.
    - ``job_name`` (str) — LSF job name (``-J``). Default: ``"nf-{run_id}"``.
    - ``resource_requirement`` (str | None) — LSF resource requirement string
      (``-R``), e.g. ``"rusage[mem=4096]"``. Default: not set.
    - ``poll_interval_s`` (float) — bjobs poll interval in seconds. Default 30.0.
    - ``output_dir`` (str) — directory for stdout/stderr logs. Default: capsule dir.
    - ``extra_env`` (dict or ``"K=V,K2=V2"``) — variables exported in the job
      (ADR-0311). They travel in the job script on ``bsub``'s stdin, never in argv
      and never on disk.

    **Required preconditions** (not verified — the job will fail loudly if wrong):
    - ``capsule_dir`` must be on a shared filesystem visible to every LSF compute host.
    - The compute host environment must have ``novafabric`` importable (same venv
      or a container that includes it).
    """

    name: str = "lsf"
    description: str = (
        "Run the captured workload as an IBM LSF batch job. "
        "Requires a shared filesystem between submit host and compute hosts."
    )

    def __init__(
        self,
        *,
        bsub_bin: str = "bsub",
        bjobs_bin: str = "bjobs",
        bkill_bin: str = "bkill",
    ) -> None:
        self._bsub = bsub_bin
        self._bjobs = bjobs_bin
        self._bkill = bkill_bin

    # ------------------------------------------------------------------
    # Protocol implementation
    # ------------------------------------------------------------------

    def supports(self) -> tuple[bool, str]:
        """Return ``(True, "")`` if LSF tools are available, else ``(False, reason)``."""
        for tool in (self._bsub, self._bjobs, self._bkill):
            if shutil.which(tool) is None:
                return False, f"`{tool}` binary not found on PATH"
        # Quick probe: bsub -h exits 0 or 1 on all known LSF versions.
        try:
            proc = subprocess.run(
                [self._bsub, "-V"],
                capture_output=True,
                timeout=5,
                env=_client_env(),
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"could not run `{self._bsub} -V`: {exc}"
        if proc.returncode not in (0, 1):
            return False, f"`{self._bsub}` returned unexpected exit code {proc.returncode}"
        return True, ""

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        opts = spec.runner_options or {}
        queue: str = str(opts.get("queue", "normal")) if opts.get("queue") else "normal"

        # Walltime: explicit option wins; then derive from spec.timeout_s.
        walltime_opt = opts.get("walltime")
        if isinstance(walltime_opt, str) and walltime_opt:
            walltime = walltime_opt
        elif spec.timeout_s is not None:
            walltime = _seconds_to_lsf_walltime(int(spec.timeout_s))
        else:
            walltime = "1:00"

        job_name_opt = opts.get("job_name")
        # A name only this run has, so a job whose id never came back can still be
        # found. A name the user chose is kept, and never used to cancel.
        own_name = (
            None if isinstance(job_name_opt, str) and job_name_opt else f"nf-{spec.run_id}"
        )
        job_name = own_name or str(job_name_opt)

        resource_req_opt = opts.get("resource_requirement")
        resource_line = (
            f"#BSUB -R {resource_req_opt}"
            if isinstance(resource_req_opt, str) and resource_req_opt
            else ""
        )

        output_dir_opt = opts.get("output_dir")
        output_dir = (
            Path(output_dir_opt)
            if isinstance(output_dir_opt, str) and output_dir_opt
            else spec.capsule_dir
        )
        # Directive values cannot be shell-quoted; refuse one that the directive
        # line would cut or extend, before anything is created or submitted.
        # One capture is one capsule. LSF reads ``name[1-5]`` as a job array, whose
        # tasks would all write into it while only one task's state and logs are read.
        if "[" in job_name:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    f"job_name {job_name!r} holds '[', which makes bsub submit a job array "
                    "and every task would write into one capsule. Remove the brackets, and "
                    "run `nova capture` inside each array task to capture an array."
                ),
            )
        try:
            n_cores = _core_count(opts.get("n_cores"))
            for option, value in (
                ("job_name", job_name), ("queue", queue), ("walltime", walltime),
                ("output_dir", str(output_dir)),
            ):
                directive_value(option, value)
            if resource_line:
                resource_line = "#BSUB -R " + directive_value(
                    "resource_requirement", str(resource_req_opt), allow_spaces=True
                )
        except ValueError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup", runner_error=str(exc)
            )
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # raising here would leave the capsule unfinalised
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=f"could not create output_dir {output_dir}: {exc}",
            )

        poll_interval = opts.get("poll_interval_s", 30.0)
        if not isinstance(poll_interval, (int, float)) or poll_interval <= 0:
            poll_interval = 30.0

        # 1. Materialize sitecustomize.py in the capsule dir (shared FS).
        try:
            (spec.capsule_dir / "sitecustomize.py").write_text(_HOOK_LOADER)
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127,
                runner_status="failed_setup",
                runner_error=(
                    f"Could not write sitecustomize.py to {spec.capsule_dir}: {exc}. "
                    "Capsule directory must be on a writable shared filesystem."
                ),
            )

        # 2. Build the LSF job script. It stays in memory: it carries extra_env
        # values, and the capsule dir is a shared filesystem that is sealed into
        # the capsule.
        command_str = " ".join(_shell_quote(a) for a in spec.command)
        # The operator's explicit extra_env is the only way a variable reaches the
        # job beyond the fixed exports above (ADR-0311).
        try:
            extra_env = shell_safe_env(coerce_str_dict(opts.get("extra_env"), name="extra_env"))
        except ValueError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup", runner_error=str(exc)
            )
        extra_exports = "".join(f"export {k}={_shell_quote(v)}\n" for k, v in extra_env.items())
        span_id = spec.env.get("NOVAFABRIC_SPAN_ID", "0" * 16)
        script_content = _LSF_SCRIPT_TEMPLATE.format(
            job_name=job_name,
            n_cores=n_cores,
            walltime=walltime,
            queue=queue,
            log_dir=str(output_dir),
            log_dir_word=_shell_quote(str(output_dir)),
            resource_line=resource_line,
            # Body lines are shell: quote every value, as SlurmRunner does.
            sitecustomize_dir=_shell_quote(str(spec.capsule_dir.absolute())),
            capsule_dir=_shell_quote(str(spec.capsule_dir.absolute())),
            span_id=_shell_quote(span_id),
            extra_exports=extra_exports,
            command=command_str,
            check_dir=_submit_dir_check(spec.capsule_dir),
        )

        scrub = functools.partial(scrub_client_output, command=spec.command, extra_env=extra_env)
        secrets = _script_secrets(spec.command, extra_env)

        # 3. Submit via bsub with the script on stdin (LSF convention). LSF copies
        # the submission environment into the job, so bsub runs with a minimal one,
        # never the user's shell (ADR-0311).
        try:
            sub = subprocess.run(
                [self._bsub],
                # A path that is not UTF-8 (the capsule's, say) goes in as its own bytes.
                input=script_content.encode(errors="surrogateescape"),
                capture_output=True,
                timeout=30,
                env=scheduler_submit_env(
                    os.environ, client_prefixes=("LSF_", "LSB_"), extra_env=extra_env
                ),
            )
        except subprocess.TimeoutExpired as exc:
            # LSF may have taken the job all the same: not "never started".
            cancelled = self._cancel_unconfirmed(own_name)
            return RunnerJobResult(
                exit_code=124,
                runner_status="timeout",
                stderr=scrub(exc.stderr or b""),
                runner_error=f"`bsub` timed out: {exc}; the job may have been submitted" + (
                    "" if cancelled["cancelled"] else
                    " and may still be running; check `bjobs`"
                ),
                runner_metadata={
                    "queue": queue, **cancelled, **_incomplete("stdout", "stderr"),
                },
            )
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127,
                runner_status="failed_setup",
                runner_error=f"LSF (bsub) not available on this system: {exc}",
            )
        except (KeyboardInterrupt, SystemExit) as exc:
            cancel_submit_on_interrupt(
                exc, lambda: self._cancel_unconfirmed(own_name),
                terminal=_LSF_TERMINAL_STATES,
                runner_metadata={"queue": queue},
            )
            raise

        if sub.returncode != 0:
            return RunnerJobResult(
                exit_code=125,
                runner_status="failed_setup",
                stdout=scrub(sub.stdout),
                stderr=scrub(sub.stderr),
                runner_error="bsub submission failed; see stderr",
            )

        job_id = self._parse_job_id(sub.stdout.decode(errors="replace"))
        if not job_id:
            return RunnerJobResult(
                exit_code=125,
                runner_status="failed_setup",
                stdout=scrub(sub.stdout),
                stderr=scrub(sub.stderr),
                runner_error="could not parse job ID from bsub output",
            )

        # 4. Poll bjobs until terminal state.
        timeout = wait_timeout_s(
            spec.timeout_s,
            lsf_walltime_s(walltime_opt) if isinstance(walltime_opt, str) else None,
        )
        deadline = time.monotonic() + timeout
        last_state = "PEND"
        # As for Slurm: LSF forgets a finished job (CLEAN_PERIOD, 1 h by default),
        # and with a long walltime the deadline is days away.
        state_read: str | None = None
        unreadable_since: float | None = None
        state_lost = False

        try:
            while (now := time.monotonic()) < deadline:
                state = self._query_state(job_id)
                if state is not None:
                    last_state = state_read = state
                    unreadable_since = None
                elif unreadable_since is None:
                    unreadable_since = now
                elif now - unreadable_since >= UNKNOWN_STATE_LIMIT_S:
                    state_lost = True
                    break
                if last_state in _LSF_TERMINAL_STATES:
                    break
                jittered_sleep(poll_interval)
        except (KeyboardInterrupt, SystemExit) as exc:
            interrupted = {"job_id": job_id, "queue": queue, "final_state": last_state}
            cancel_on_interrupt(
                exc, job_id,
                cancel=self.cancel,
                query=self._query_state,
                terminal=_LSF_TERMINAL_STATES,
                poll_interval=poll_interval,
                runner_metadata=interrupted,
                read_output=lambda: self._read_masked_logs(
                    output_dir, job_id, secrets, INTERRUPT_SETTLE_INTERVAL_S, interrupted
                ),
            )
            raise

        # Deadline passed with the job pending/running: cancel it (capture-runners-04).
        cancel_outcome: dict[str, Any] = {}
        if last_state not in _LSF_TERMINAL_STATES:
            cancel_outcome = cancel_after_deadline(
                job_id,
                cancel=self.cancel,
                query=self._query_state,
                terminal=_LSF_TERMINAL_STATES,
                poll_interval=poll_interval,
            )

        # 5. Read stdout/stderr from the log files LSF wrote.
        # LSF appends %J (job ID) to the log filenames.
        log_metadata: dict[str, Any] = {}
        keyword, reason = (None, "")
        if last_state in _LSF_TERMINAL_STATES - _LSF_SUCCESS_STATES:
            keyword, reason = self._exit_reason(job_id)
        # Asked before the logs are read: such a job has no `-e` file to lose.
        never_started = last_state == "EXIT" and keyword in _LSF_NOT_KILLS
        if last_state in _LSF_TERMINAL_STATES:
            _mask_job_report(
                output_dir / f"stdout.{job_id}.log", secrets, poll_interval, log_metadata
            )
            stdout_bytes, stderr_bytes = read_finished_logs(
                output_dir / f"stdout.{job_id}.log", output_dir / f"stderr.{job_id}.log",
                poll_interval=poll_interval, metadata=log_metadata,
                require_stderr=not never_started,
            )
            stdout_bytes = _masked_report(stdout_bytes, secrets)
        else:
            stdout_bytes, stderr_bytes = self._read_masked_logs(
                output_dir, job_id, secrets, poll_interval, log_metadata
            )

        runner_metadata: dict[str, Any] = {
            "job_id": job_id,
            "queue": queue,
            "final_state": last_state,
            **cancel_outcome,
            **log_metadata,
        }

        if last_state not in _LSF_TERMINAL_STATES:
            error = f"bjobs still reports state {last_state!r} after {timeout}s"
            if state_lost:
                # The last state read is not what the job is doing now.
                runner_metadata.update(final_state="UNKNOWN", last_state_read=state_read)
                error = (
                    f"the state of job {job_id} could not be read for "
                    f"{UNKNOWN_STATE_LIMIT_S:.0f}s (last state read: {state_read or 'none'}); "
                    "its outcome is unknown"
                )
                if not cancel_outcome.get("cancelled"):
                    error += " and it may still be running; check `bjobs`"
            return RunnerJobResult(
                exit_code=124,
                runner_status="timeout",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=error,
                runner_metadata=runner_metadata,
            )

        if command_not_run(spec.capsule_dir) and last_state == "EXIT":
            return RunnerJobResult(
                exit_code=NOT_RUN_EXIT,
                runner_status="failed_setup",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=NOT_RUN_ERROR,
                runner_metadata=runner_metadata,
            )

        workload_exit = 0 if last_state in _LSF_SUCCESS_STATES else self._exit_code(job_id)

        if never_started:
            # The job script never ran, so it left no marker of its own.
            return RunnerJobResult(
                exit_code=NOT_RUN_EXIT,
                runner_status="failed_setup",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=f"LSF did not start the job, so the command was not run: {reason}",
                runner_metadata=runner_metadata,
            )
        killed_by = _kill_text(keyword, reason)

        return RunnerJobResult(
            exit_code=workload_exit,
            runner_status="killed" if killed_by else "completed",
            runner_error=killed_by,
            stdout=stdout_bytes,
            stderr=stderr_bytes,
            runner_metadata=runner_metadata,
        )

    def _exit_code(self, job_id: str) -> int:
        """The exit code of a job in ``EXIT``; 1 when LSF does not report one."""
        try:
            done = subprocess.run(
                [self._bjobs, "-noheader", "-o", "exit_code", job_id],
                capture_output=True, timeout=30, env=_client_env(),
            )
            code = int(done.stdout.split()[0])
        except Exception:  # noqa: BLE001 — "-", an older bjobs, a timeout
            return 1
        return code if done.returncode == 0 and 0 < code < 256 else 1

    def _kill_reason(self, job_id: str) -> str | None:
        """LSF's termination reason (``TERM_*``) for a job it saw killed, else ``None``.

        An exit code above 128 is not enough: a program can return 137 itself.
        """
        return _kill_text(*self._exit_reason(job_id))

    def _exit_reason(self, job_id: str) -> tuple[str | None, str]:
        """The ``TERM_*`` keyword of ``bjobs``' exit reason, and the whole reason.

        ``(None, "")`` when LSF gives none.
        """
        try:
            done = subprocess.run(
                [self._bjobs, "-noheader", "-o", "exit_reason", job_id],
                capture_output=True, timeout=30, env=_client_env(),
            )
            reason = done.stdout.decode(errors="replace").strip()
        except Exception:  # noqa: BLE001 — an older bjobs, a timeout
            return None, ""
        found = _LSF_KILL_REASON.search(reason)
        if done.returncode != 0 or found is None:
            return None, ""
        return found[0], reason

    def _cancel_unconfirmed(self, job_name: str | None) -> dict[str, Any]:
        """Cancel the job an unfinished ``bsub`` may have submitted; the outcome."""
        if job_name is None:
            return {"cancelled": False, "cancel_error": "the job_name option may not be unique"}
        return cancel_unconfirmed(
            job_name,
            find_argv=[self._bjobs, "-noheader", "-o", "jobid", "-J", job_name],
            env=_client_env(),
            cancel=self.cancel,
            query=self._query_state,
            terminal=_LSF_TERMINAL_STATES,
        )

    def cancel(self, job_id: str) -> None:
        """Cancel a running LSF job via ``bkill``.

        Raises :class:`subprocess.CalledProcessError` if bkill fails.
        """
        subprocess.run(
            [self._bkill, job_id],
            capture_output=True,
            check=True,
            timeout=15,
            env=_client_env(),
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_job_id(self, bsub_output: str) -> str:
        """Extract the numeric job ID from bsub stdout.

        bsub prints: ``Job <12345> is submitted to queue <normal>.``
        We return the numeric job ID as a string (e.g. ``"12345"``).
        """
        m = _BSUB_JOBID_RE.search(bsub_output)
        if not m:
            return ""
        return m.group(1)

    def _query_state(self, job_id: str) -> str | None:
        """Call ``bjobs -noheader <job_id>`` and return the STAT column value.

        Returns ``None`` if bjobs fails or the job is not found.
        The STAT column is the third whitespace-delimited field in the
        ``bjobs -noheader`` output line:
            ``JOBID USER STAT QUEUE FROM_HOST EXEC_HOST JOB_NAME SUBMIT_TIME``
        """
        try:
            proc = subprocess.run(
                [self._bjobs, "-noheader", job_id],
                capture_output=True,
                timeout=10,
                env=_client_env(),
            )
        except (subprocess.TimeoutExpired, OSError):
            return None

        if proc.returncode != 0:
            return None

        return self._parse_status(proc.stdout.decode(errors="replace"))

    def _parse_status(self, bjobs_output: str) -> str | None:
        """Parse the STAT field from ``bjobs -noheader`` output.

        ``bjobs -noheader`` output columns (space-separated, variable width):
            JOBID  USER  STAT  QUEUE  FROM_HOST  EXEC_HOST  JOB_NAME  SUBMIT_TIME

        The STAT field is the third token on the first non-empty line.
        """
        for line in bjobs_output.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                return parts[2]
        return None

    def _read_masked_logs(
        self, output_dir: Path, job_id: str, secrets: list[tuple[bytes, bytes]],
        poll_interval: float, metadata: dict[str, Any],
    ) -> tuple[bytes, bytes]:
        """:meth:`_read_log_files` once the job report's secrets are masked."""
        _mask_job_report(
            output_dir / f"stdout.{job_id}.log", secrets, poll_interval, metadata
        )
        stdout, stderr = self._read_log_files(
            output_dir, job_id, metadata,
            lost_if_absent=(
                output_dir / f"stdout.{job_id}.log", output_dir / f"stderr.{job_id}.log",
            ),
        )
        return _masked_report(stdout, secrets), stderr

    def _read_log_files(
        self, output_dir: Path, job_id: str, metadata: dict[str, Any] | None = None,
        *, lost_if_absent: tuple[Path, ...] = (),
    ) -> tuple[bytes, bytes]:
        """Read this job's ``stdout.<jobid>.log`` / ``stderr.<jobid>.log`` (``%J``).

        Only the exact files: a missing one reads as empty. A fallback to "any
        ``stdout.*.log``" once filed another job's output — from a shared
        ``output_dir`` — into this run's capsule (review capture-runners-18).
        """
        return read_log_pair(
            output_dir / f"stdout.{job_id}.log", output_dir / f"stderr.{job_id}.log",
            metadata={} if metadata is None else metadata,
            lost_if_absent=lost_if_absent,
        )


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _kill_text(keyword: str | None, reason: str) -> str | None:
    """What to report for a job LSF killed; ``None`` when the reason is not a kill."""
    if keyword is None or keyword in _LSF_NOT_KILLS:
        return None
    return f"LSF terminated the job: {reason}"


def _submit_dir_check(capsule_dir: Path) -> str:
    """The job script's refusal to run in the directory LSF falls back to.

    A host without the submit directory runs the job in ``/tmp``. A site or user can
    also have LSF start jobs elsewhere (``DEFAULT_JOB_CWD``, ``bsub -cwd``), so the
    job is never moved: only one that is in ``/tmp`` has to show that it can enter
    ``LS_SUBCWD``, LSF's name for the submit directory. An unset variable counts as
    a failure there, since ``cd ""`` goes nowhere and succeeds.
    """
    return enter_submit_dir(
        '[ ! . -ef /tmp ] || { [ -n "$LS_SUBCWD" ] && (cd "$LS_SUBCWD"); }',
        '"$LS_SUBCWD"',
        capsule_dir,
    )


def _shell_quote(arg: str) -> str:
    """POSIX-shell quoting (``shlex.quote``, as SlurmRunner).

    ``$``, backticks, ``;``, ``&``, ``|`` and ``\\`` in an ``extra_env`` value reach
    the job verbatim instead of being expanded or executed by its shell.
    """
    return shlex.quote(arg)


#: What LSF's job report prints above its copy of the submitted script, and the line
#: that ends the report ("The output (if any) is above this job summary.").
_REPORT_SCRIPT = b"# LSBATCH: User input"
_REPORT_END = b"The output (if any)"


def _script_secrets(command: list[str], extra_env: dict[str, str]) -> list[tuple[bytes, bytes]]:
    """``(text, same text masked)`` for each part of the job script that holds a secret.

    Both have the same length, so a log is masked in place whatever its size. Encoded
    as the script is for ``bsub``: an argument that is not UTF-8 is matched as the bytes
    the report quotes.
    """
    pairs = []
    for name, value in extra_env.items():
        quoted = _shell_quote(value).encode(errors="surrogateescape")
        export = f"export {name}=".encode()
        pairs.append((export + quoted, export + b"*" * len(quoted)))
    args = [_shell_quote(a).encode(errors="surrogateescape") for a in command]
    masked = [
        arg if kept == raw else b"*" * len(arg)
        for arg, raw, kept in zip(args, command, mask_secret_flag_values(command), strict=True)
    ]
    if masked != args:
        pairs.append((b" ".join(args), b" ".join(masked)))
    return pairs


def _mask_in_place(log: bytearray | mmap.mmap, secrets: list[tuple[bytes, bytes]]) -> bool:
    """Mask *secrets* in the job report in *log*; whether the whole report was there."""
    start = log.find(_REPORT_SCRIPT)
    if start < 0:
        return False
    for text, masked in secrets:
        at = log.find(text, start)
        while at >= 0:
            log[at : at + len(text)] = masked
            at = log.find(text, at + len(text))
    return log.find(_REPORT_END, start) >= 0


def _masked_report(stdout: bytes, secrets: list[tuple[bytes, bytes]]) -> bytes:
    log = bytearray(stdout)
    _mask_in_place(log, secrets)
    return bytes(log)


def _mask_job_report(
    path: Path,
    secrets: list[tuple[bytes, bytes]],
    poll_interval: float,
    metadata: dict[str, Any],
) -> None:
    """Mask the job script's secrets in the log file LSF wrote.

    LSF adds a job report to the ``-o`` file, and the report quotes the whole script:
    ``extra_env`` values and secret arguments included. The file is on a shared
    filesystem and, by default, in the capsule that is about to be sealed. Waits a
    little for the report, which LSF may write just after the job ends. When the whole
    report was not masked, a warning says so and *metadata* gets ``job_report_unmasked``.
    """
    if not secrets:
        return
    problem = _masking_problem(path, secrets, poll_interval)
    if problem is None:
        return
    metadata["job_report_unmasked"] = True
    logger.warning(
        "the LSF job report in %s was not masked: %s. LSF quotes the job script there, "
        "so extra_env values and secret arguments may be, or become, readable in that "
        "file; check it before you share the capsule or the directory",
        path, problem,
    )


def _masking_problem(
    path: Path, secrets: list[tuple[bytes, bytes]], poll_interval: float
) -> str | None:
    """Mask the job report in *path*; why it is not known to be masked, else ``None``."""
    for attempt in range(LOG_SETTLE_POLLS):
        if attempt:
            jittered_sleep(min(poll_interval, 1.0))
        try:
            # The workload can write here: never follow a link or block on a FIFO.
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"the log cannot be rewritten ({exc.strerror})"
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return "it is not a regular file"
            if info.st_size:
                with mmap.mmap(fd, 0) as log:
                    if _mask_in_place(log, secrets):
                        return None
        except (OSError, ValueError) as exc:
            return f"the log cannot be rewritten ({exc})"
        finally:
            os.close(fd)
    return "the complete report was not in the log yet"


def _core_count(raw: object) -> int:
    """The ``n_cores`` option as a slot count: 1 when unset, else an integer >= 1."""
    if raw is None or raw == "":
        return 1
    try:
        count = int(str(raw))
    except ValueError:
        count = 0
    if count < 1:
        raise ValueError(f"n_cores must be an integer of at least 1, got {raw!r}")
    return count


def _seconds_to_lsf_walltime(total_seconds: int) -> str:
    """Convert seconds to ``H:MM`` walltime format used by LSF ``-W``."""
    total_minutes = max(1, (total_seconds + 59) // 60)
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}:{minutes:02d}"
