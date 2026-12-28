"""SLURM runner (ADR-0025 Runners.4).

Runs the captured workload via ``sbatch`` on a SLURM cluster, polls
``sacct`` for completion, and reads stdout/stderr from the job's
output files. Capsule directory MUST be on a filesystem shared between
the submit node and the compute node — typically the cluster's home or
scratch (``/scratch``, ``/lustre/...``, etc.). The runner does NOT
rsync artifacts; we trust the shared FS.

It does the minimum to satisfy the protocol on a real cluster:
- Submit a generated batch script to ``sbatch`` on **stdin** — never as
  ``--wrap <script>``: argv is readable by every user on the submit host
  (``ps``, ``/proc/<pid>/cmdline``), and the script carries ``extra_env`` values
- Poll ``scontrol`` / ``sacct`` for state
- Read the per-job ``slurm-<jobid>.out`` / ``.err`` files

Validated against at least 2 distinct cluster configurations is queued
as a v0.6.x acceptance gate (per ROADMAP and ADR-0025) — for now, the
unit tests use mocked subprocess so this lands without a live cluster
in CI.
"""
from __future__ import annotations

import functools
import logging
import math
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from novafabric.runners._env import (
    forwardable_env,
    scheduler_submit_env,
    scrub_client_output,
    shell_safe_env,
)
from novafabric.runners._local import _incomplete
from novafabric.runners._options import coerce_str_dict
from novafabric.runners._poll import (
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
    read_finished_logs,
    read_log_pair,
    slurm_time_s,
    wait_timeout_s,
)
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec


def _client_env() -> dict[str, str]:
    """Minimal environment for the query and cancel commands (scontrol, sacct).

    The same rule as the submit command (ADR-0311), without ``extra_env``: these
    commands need the client's own variables, not the user's shell.
    """
    return scheduler_submit_env(os.environ, client_prefixes=("SLURM_", "SBATCH_"))


logger = logging.getLogger(__name__)


def _cluster_args(cluster: str | None) -> list[str]:
    """``-M <cluster>`` when sbatch named one: job ids are only unique per cluster."""
    return ["-M", cluster] if cluster else []


# sacct end states. JobState column values that mean "done, succeeded".
# https://slurm.schedmd.com/sacct.html#lbAJ
_SACCT_SUCCESS_STATES = {"COMPLETED"}
# All terminal states (success, failure, cancelled, timeout, etc.)
_SACCT_TERMINAL_STATES = {
    "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY",
    "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED",
}

# sbatch prints "Submitted batch job 12345" on success; capture the id.
_SBATCH_JOBID_RE = re.compile(r"Submitted batch job (\d+)")


def _shell_quote(arg: str) -> str:
    """POSIX-shell quoting for the batch script.

    ``shlex.quote``: a value is either left bare (only ``[A-Za-z0-9@%+=:,./_-]``) or
    single-quoted whole, so ``$``, backticks, ``;``, ``&``, ``|``, ``*`` and ``\\``
    reach the job verbatim instead of being expanded or executed by its shell.
    """
    return shlex.quote(arg)


#: Interpreter line for the batch script. ``sbatch`` refuses a script on stdin
#: without one; ``/bin/sh`` is what ``--wrap`` used.
_BATCH_SHEBANG = "#!/bin/sh"


def _build_batch_script(
    command: list[str],
    env: dict[str, str],
    capsule_dir: Path,
    extra_env: dict[str, str] | None = None,
) -> str:
    """Build the batch script ``sbatch`` reads from its stdin.

    The script holds the operator's ``extra_env`` values (API keys, by design), so
    it must never be passed as ``sbatch --wrap <script>``: argv is readable by every
    user on the submit host. :meth:`SlurmRunner.run` feeds it on stdin instead.

    Exports the orchestrator-provided env vars, prepends the capsule
    directory (which contains ``sitecustomize.py``) to ``PYTHONPATH``
    so the compute node's Python auto-installs NovaFabric's hooks at
    startup, and execs the user's command.

    The ``PYTHONPATH`` injection is what makes wire-level capture
    actually fire on the compute node — without it, the workload runs
    bare and ``model-calls.jsonl`` ends up empty regardless of what
    the workload does. (Surfaced by the v0.6.11 live e2e test on a
    real cluster.)
    """
    # The workload may change directory, and its children read these two.
    capsule_dir = capsule_dir.absolute()
    lines: list[str] = [_BATCH_SHEBANG, "set -e"]
    # ``--chdir`` alone is not enough: a node without the directory must not run the
    # command somewhere else.
    submit_dir = _shell_quote(str(Path.cwd()))
    lines.append(enter_submit_dir(f"cd {submit_dir}", submit_dir, capsule_dir))
    # Default-deny (ADR-0270). PATH is the one addition SLURM needs: the batch
    # script runs on a compute node that must find the same interpreter.
    # The operator's explicit ``extra_env`` is the only other way in (ADR-0311).
    forwarded = forwardable_env(env, also_allow={"PATH"})
    forwarded.update(extra_env or {})
    for k, v in forwarded.items():
        lines.append(f"export {k}={_shell_quote(v)}")
    # Make sure NOVAFABRIC_CAPSULE_DIR points at the (shared-FS) path.
    lines.append(f"export NOVAFABRIC_CAPSULE_DIR={_shell_quote(str(capsule_dir))}")
    # Prepend the capsule dir to PYTHONPATH so sitecustomize.py
    # (materialized there by SlurmRunner.run()) auto-loads. The operator's
    # extra_env PYTHONPATH, else the orchestrator's, stays behind the loader.
    existing_pythonpath = (extra_env or {}).get("PYTHONPATH", env.get("PYTHONPATH", ""))
    new_pythonpath = (
        f"{capsule_dir}:{existing_pythonpath}"
        if existing_pythonpath else str(capsule_dir)
    )
    lines.append(f"export PYTHONPATH={_shell_quote(new_pythonpath)}")
    lines.append("exec " + " ".join(_shell_quote(a) for a in command))
    return "\n".join(lines) + "\n"


class SlurmRunner:
    """Run the captured workload as a SLURM batch job.

    Required ``runner_options``:

    - ``partition`` (str) — SLURM partition (queue) to submit to.

    Optional ``runner_options``:

    - ``account`` (str) — SLURM account / project (``--account``).
    - ``qos`` (str) — quality-of-service (``--qos``).
    - ``time`` (str) — wall-clock limit, e.g. ``"00:30:00"`` (``--time``).
      If unset, derived from ``spec.timeout_s`` (or SLURM partition default).
    - ``nodes`` (int) — number of nodes (``--nodes``). Default 1.
    - ``gres`` (str) — generic resources, e.g. ``"gpu:a100:1"`` (``--gres``).
    - ``mem`` (str) — memory request, e.g. ``"4G"`` (``--mem``).
    - ``constraint`` (str) — node feature constraint (``--constraint``).
    - ``poll_interval_s`` (float) — sacct poll interval. Default 5.0.
    - ``output_dir`` (str) — where to write slurm-<jobid>.out/.err.
      Default: capsule dir.
    - ``extra_env`` (dict or ``"K=V,K2=V2"``) — variables exported in the job
      (ADR-0311). They travel in the batch script on ``sbatch``'s stdin, never in
      argv; SLURM stores that script with the job.

    **Required preconditions** (the runner does NOT verify these — the
    job will fail loudly if they are wrong):
    - ``capsule_dir`` is on a filesystem shared between the submit node
      and any compute node SLURM might allocate.
    - The image / environment on the compute node has ``novafabric``
      importable (typically by activating the same venv the submitter
      uses, or by using a container runner like ``apptainer``).
    """

    @staticmethod
    def _parse_scontrol_show_job(output: str) -> tuple[str | None, str]:
        """Parse the relevant fields from ``scontrol show job <jobid>``.

        scontrol output is space-separated key=value pairs (sometimes
        wrapped across lines). We only care about ``JobState`` and
        ``ExitCode``; everything else is ignored.

        Returns ``(state, exit_code_str)`` or ``(None, "")`` if the
        output doesn't contain a JobState (e.g., "Invalid job id").
        """
        state: str | None = None
        exit_code = ""
        for token in output.split():
            if token.startswith("JobState="):
                state = token[len("JobState="):]
            elif token.startswith("ExitCode="):
                exit_code = token[len("ExitCode="):]
        return state, exit_code

    def cancel(self, jobid: str, *, cluster: str | None = None) -> None:
        """Cancel a SLURM job via ``scancel`` (``-M <cluster>`` on a multi-cluster setup).

        Raises :class:`subprocess.CalledProcessError` if scancel fails.
        """
        argv = [self._scancel, *_cluster_args(cluster), jobid]
        subprocess.run(argv, capture_output=True, check=True, timeout=15, env=_client_env())

    def _query_state(
        self, jobid: str, *, cluster: str | None = None
    ) -> tuple[str | None, str]:
        """Query the current state of ``jobid``.

        Tries ``scontrol show job`` first (fast, slurmdbd-independent),
        falls back to ``sacct`` (durable, needs slurmdbd). Returns
        ``(state, exit_code_str)``; either may be empty if neither
        tool is currently usable for this job.
        """
        # Primary: scontrol (works without slurmdbd; fast)
        try:
            sc = subprocess.run(
                [self._scontrol, *_cluster_args(cluster), "show", "job", jobid],
                capture_output=True, timeout=10,
                env=_client_env(),
            )
            if sc.returncode == 0:
                state, exit_code = self._parse_scontrol_show_job(
                    sc.stdout.decode(errors="replace")
                )
                if state is not None:
                    return state, exit_code
        except (subprocess.TimeoutExpired, OSError):
            pass

        # Fallback: sacct (needs slurmdbd; durable)
        try:
            sacct = subprocess.run(
                [self._sacct, *_cluster_args(cluster), "-j", jobid,
                 "--format=JobID,State,ExitCode",
                 "--noheader", "--parsable2"],
                capture_output=True, timeout=10,
                env=_client_env(),
            )
            if sacct.returncode == 0:
                lines = [
                    line for line
                    in sacct.stdout.decode(errors="replace").splitlines()
                    if line.strip()
                ]
                if lines:
                    parts = lines[0].split("|")
                    if len(parts) >= 2:
                        state = parts[1].split()[0]  # strip trailing flags
                        exit_code = parts[2] if len(parts) >= 3 else ""
                        return state, exit_code
        except (subprocess.TimeoutExpired, OSError):
            pass

        return None, ""

    name: str = "slurm"
    description: str = (
        "Run the captured workload as a SLURM batch job. "
        "Requires runner_options['partition'] and a shared filesystem."
    )

    def __init__(
        self,
        *,
        sbatch_bin: str = "sbatch",
        sacct_bin: str = "sacct",
        scontrol_bin: str = "scontrol",
        scancel_bin: str = "scancel",
        squeue_bin: str = "squeue",
    ) -> None:
        self._sbatch = sbatch_bin
        self._scancel = scancel_bin
        self._squeue = squeue_bin
        self._sacct = sacct_bin
        # scontrol added in v0.6.10 (live-cluster validation finding):
        # `sacct` requires slurmdbd, which is NOT installed in many
        # development / minimal SLURM clusters. `scontrol show job
        # <jobid>` reads directly from slurmctld memory and works
        # without slurmdbd. We use scontrol as the primary state
        # source and fall back to sacct (which has the advantage of
        # working long after slurmctld has forgotten the job, ~5 min).
        self._scontrol = scontrol_bin
        # Cached AcctGatherEnergyType probe (see _energy_counter_available).
        self._energy_counter: bool | None = None

    def supports(self) -> tuple[bool, str]:
        # sacct is no longer strictly required (scontrol covers state
        # for the recent-job window). But we still probe for it because
        # the fallback path uses it. Same for scontrol.
        for tool in (self._sbatch, self._sacct, self._scontrol):
            if shutil.which(tool) is None:
                return False, f"`{tool}` binary not found on PATH"
        # `sbatch --version` exits 0 if SLURM is properly installed.
        try:
            proc = subprocess.run(
                [self._sbatch, "--version"], capture_output=True, timeout=5,
                env=_client_env(),
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"could not run `{self._sbatch} --version`: {exc}"
        if proc.returncode != 0:
            return False, f"`{self._sbatch}` is not usable"
        return True, ""

    def _cancel_unconfirmed(self, job_name: str | None) -> dict[str, Any]:
        """Cancel the job an unfinished ``sbatch`` may have submitted; the outcome."""
        if job_name is None:
            return {"cancelled": False, "cancel_error": "SBATCH_JOB_NAME hides the job"}
        return cancel_unconfirmed(
            job_name,
            find_argv=[self._squeue, "--noheader", f"--name={job_name}", "--format=%i"],
            env=_client_env(),
            cancel=self.cancel,
            query=lambda j: self._query_state(j)[0],
            terminal=_SACCT_TERMINAL_STATES,
        )

    def _energy_counter_available(self, cluster: str | None = None) -> bool:
        """Whether SLURM actually has an energy-gathering plugin loaded.

        ``AccountingStorageTRES`` routinely lists ``energy`` while
        ``AcctGatherEnergyType`` is unset — the default on any cloud VM, where
        neither IPMI nor RAPL is exposed to the guest. SLURM then renders the
        unpopulated TRES as the literal ``0`` and NovaFabric cannot tell that
        from a real near-zero reading. Probing the plugin resolves it, and is
        correct even for a job that genuinely consumed almost nothing (B1).

        Cached: the value cannot change while a job runs. Fail-closed — an
        unreadable config means we do not claim a counter.
        """
        if self._energy_counter is not None:
            return self._energy_counter
        available = False
        try:
            proc = subprocess.run(
                [self._scontrol, *_cluster_args(cluster), "show", "config"],
                capture_output=True, timeout=10,
                env=_client_env(),
            )
            if proc.returncode == 0:
                for line in proc.stdout.decode(errors="replace").splitlines():
                    if line.split("=")[0].strip() != "AcctGatherEnergyType":
                        continue
                    value = line.partition("=")[2].strip().lower()
                    available = value not in (
                        "", "(null)", "none", "acct_gather_energy/none",
                    )
                    break
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("could not probe AcctGatherEnergyType: %s", exc)
        self._energy_counter = available
        return available

    def _capture_energy(
        self, jobid: str, spec: RunnerJobSpec, *, cluster: str | None = None
    ) -> bool:
        """Query ``sacct`` for the job's measured energy and record a receipt.

        Best-effort, fail-open (ADR-0093 §A2): a missing column, an unconfigured
        ``acct_gather_energy``, or any subprocess error simply records no
        receipt and never fails the run. Returns ``True`` iff a receipt was
        written. Factored so the parse/receipt step
        (:func:`capture_slurm_energy`) is unit-tested without a live cluster.
        """
        from novafabric._capsule_fs import CapsuleEntryError
        from novafabric.runners._slurm_energy import (
            SACCT_ENERGY_FORMAT,
            capture_slurm_energy,
        )

        try:
            proc = subprocess.run(
                [self._sacct, *_cluster_args(cluster), "-j", jobid,
                 f"--format={SACCT_ENERGY_FORMAT}", "--parsable2"],
                capture_output=True, timeout=15,
                env=_client_env(),
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("sacct energy query failed for job %s: %s", jobid, exc)
            return False
        if proc.returncode != 0:
            return False

        run_id = spec.run_id or jobid
        node_id = spec.env.get("NOVAFABRIC_NODE_ID") or "slurm"
        try:
            receipt = capture_slurm_energy(
                capsule_dir=spec.capsule_dir,
                job_id=jobid,
                sacct_output=proc.stdout.decode(errors="replace"),
                run_id=run_id,
                node_id=node_id,
                energy_counter_available=self._energy_counter_available(cluster),
            )
        except (OSError, CapsuleEntryError) as exc:
            # CapsuleEntryError: a link/FIFO planted at the receipts path, or a
            # required capsule file that is present but unusable, is refused --
            # never written through or over. Fail-open: the job result stands.
            logger.warning("could not write energy receipt for job %s: %s", jobid, exc)
            return False
        return receipt is not None

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        opts = spec.runner_options or {}
        partition = opts.get("partition") if isinstance(opts.get("partition"), str) else None
        if not partition:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    "SlurmRunner requires runner_options['partition']. "
                    "Pass --runner-option partition=<queue>."
                ),
            )

        # v0.6.11: materialize the sitecustomize hook loader into the
        # capsule directory (which is on shared FS and visible to the
        # compute node). The batch script's PYTHONPATH points at the
        # capsule_dir so Python auto-loads it at interpreter startup
        # and NovaFabric's hooks install before the user's code runs.
        # Without this, wire-level capture silently no-ops on SLURM —
        # the model-calls.jsonl file is created but never written to.
        from novafabric.runners._sitecustomize import HOOK_LOADER
        try:
            (spec.capsule_dir / "sitecustomize.py").write_text(HOOK_LOADER)
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    f"Could not write sitecustomize.py to {spec.capsule_dir}: {exc}. "
                    "Capsule directory must be on a writable shared filesystem."
                ),
            )

        output_dir_opt = opts.get("output_dir")
        output_dir = (
            Path(output_dir_opt) if isinstance(output_dir_opt, str) and output_dir_opt
            else spec.capsule_dir
        )
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # raising here would leave the capsule unfinalised
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=f"could not create output_dir {output_dir}: {exc}",
            )

        # Build sbatch argv.
        argv: list[str] = [
            self._sbatch,
            f"--partition={partition}",
            "--parsable",  # print just the job id on stdout
            # One capture is one attempt: a requeued job starts its script again from
            # the beginning, in the same capsule (https://slurm.schedmd.com/sbatch.html).
            "--no-requeue",
            f"--output={output_dir}/slurm-%j.out",
            f"--error={output_dir}/slurm-%j.err",
            # The job runs where ``nova capture`` was run, as the local, LSF and PBS
            # jobs do: relative paths in the command, in ``output_dir`` and in the
            # capsule path mean the same on both sides.
            f"--chdir={Path.cwd()}",
        ]
        for opt_name, sbatch_flag in (
            ("account", "--account"),
            ("qos", "--qos"),
            ("nodes", "--nodes"),
            ("gres", "--gres"),
            ("mem", "--mem"),
            ("constraint", "--constraint"),
        ):
            value = opts.get(opt_name)
            if isinstance(value, (str, int)) and str(value):
                argv.append(f"{sbatch_flag}={value}")

        # Time limit: explicit `time` option, else derive from spec.timeout_s.
        time_opt = opts.get("time")
        if isinstance(time_opt, str) and time_opt:
            argv.append(f"--time={time_opt}")
        elif spec.timeout_s is not None:
            mins = max(1, math.ceil(spec.timeout_s / 60))
            argv.append(f"--time={mins}")

        try:
            extra_env = shell_safe_env(coerce_str_dict(opts.get("extra_env"), name="extra_env"))
        except ValueError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup", runner_error=str(exc)
            )
        # One capture is one capsule. SBATCH_ARRAY_INX makes sbatch run an array, whose
        # tasks would all write into it while only one task's state and logs are read.
        if extra_env.get("SBATCH_ARRAY_INX", os.environ.get("SBATCH_ARRAY_INX")):
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    "SBATCH_ARRAY_INX is set, so sbatch would submit a job array and "
                    "every task would write into one capsule. Unset it, and run "
                    "`nova capture` inside each array task to capture an array."
                ),
            )
        # A name only this run has, so a job whose id never came back can still be
        # found. A name the user chose is kept, and never used to cancel.
        job_name: str | None = None
        if not extra_env.get("SBATCH_JOB_NAME", os.environ.get("SBATCH_JOB_NAME")):
            job_name = f"nf-{spec.run_id}"
            argv.append(f"--job-name={job_name}")
        script = _build_batch_script(spec.command, spec.env, spec.capsule_dir, extra_env)
        scrub = functools.partial(scrub_client_output, command=spec.command, extra_env=extra_env)

        # 1. Submit. The script goes on stdin: sbatch reads it from there when no
        # script file is named, and argv (``ps``, /proc/<pid>/cmdline) is readable
        # by every user on the submit host. sbatch propagates its own environment
        # into the job by default (--export=ALL), so it runs with a minimal one,
        # never the user's shell (ADR-0311).
        try:
            sub = subprocess.run(
                argv,
                # A submit directory whose name is not UTF-8 goes back as its own bytes.
                input=script.encode(errors="surrogateescape"),
                capture_output=True,
                timeout=30,
                env=scheduler_submit_env(
                    os.environ, client_prefixes=("SLURM_", "SBATCH_"), extra_env=extra_env
                ),
            )
        except subprocess.TimeoutExpired as exc:
            # The controller may have taken the job all the same: not "never started".
            cancelled = self._cancel_unconfirmed(job_name)
            return RunnerJobResult(
                exit_code=124, runner_status="timeout",
                stderr=scrub(exc.stderr or b""),
                runner_error=f"`sbatch` timed out: {exc}; the job may have been submitted" + (
                    "" if cancelled["cancelled"] else
                    " and may still be running; check `squeue`"
                ),
                runner_metadata={
                    "partition": partition, **cancelled, **_incomplete("stdout", "stderr"),
                },
            )
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=str(exc),
            )
        except (KeyboardInterrupt, SystemExit) as exc:
            cancel_submit_on_interrupt(
                exc, lambda: self._cancel_unconfirmed(job_name),
                terminal=_SACCT_TERMINAL_STATES,
                runner_metadata={"partition": partition},
            )
            raise
        if sub.returncode != 0:
            return RunnerJobResult(
                exit_code=125, runner_status="failed_setup",
                stdout=scrub(sub.stdout), stderr=scrub(sub.stderr),
                runner_error="sbatch submission failed; see stderr",
            )

        out = sub.stdout.decode(errors="replace").strip()
        # --parsable returns "<jobid>[;cluster]". A bare integer is also valid.
        jobid, _, parsable_cluster = (part.strip() for part in out.partition(";"))
        if not jobid.isdigit():
            # Fallback to legacy "Submitted batch job <id>" parser.
            m = _SBATCH_JOBID_RE.search(sub.stdout.decode(errors="replace"))
            jobid = m.group(1) if m else ""
            parsable_cluster = ""  # not --parsable output: no cluster field
        if not jobid:
            return RunnerJobResult(
                exit_code=125, runner_status="failed_setup",
                stdout=scrub(sub.stdout), stderr=scrub(sub.stderr),
                runner_error="could not parse job id from sbatch output",
            )

        cluster = parsable_cluster or None

        # 2. Poll for terminal state.
        # Strategy (added v0.6.10 after live-cluster validation):
        #   - PRIMARY: `scontrol show job <jobid>` — reads directly from
        #     slurmctld, works without slurmdbd. Returns 'JobState=...'
        #     and 'ExitCode=N:M'. Becomes "Invalid job id" once
        #     slurmctld forgets the job (~5 min after completion).
        #   - FALLBACK: `sacct` — needs slurmdbd. Available indefinitely
        #     when slurmdbd is configured.
        time_limit = (
            time_opt if isinstance(time_opt, str) and time_opt
            else extra_env.get("SBATCH_TIMELIMIT", os.environ.get("SBATCH_TIMELIMIT"))
        )
        timeout = wait_timeout_s(
            spec.timeout_s, slurm_time_s(time_limit) if time_limit else None
        )
        poll_interval = opts.get("poll_interval_s", 5.0)
        if not isinstance(poll_interval, (int, float)) or poll_interval <= 0:
            poll_interval = 5.0

        deadline = time.monotonic() + timeout
        last_state = "PENDING"
        exit_code_str = ""
        state_read: str | None = None
        unreadable_since: float | None = None
        state_lost = False
        try:
            while (now := time.monotonic()) < deadline:
                state, exit_code_str_candidate = self._query_state(jobid, cluster=cluster)
                if state is not None:
                    last_state = state_read = state
                    unreadable_since = None
                    if exit_code_str_candidate:
                        exit_code_str = exit_code_str_candidate
                elif unreadable_since is None:
                    unreadable_since = now
                elif now - unreadable_since >= UNKNOWN_STATE_LIMIT_S:
                    state_lost = True
                    break
                if last_state in _SACCT_TERMINAL_STATES:
                    break
                jittered_sleep(poll_interval)
        except (KeyboardInterrupt, SystemExit) as exc:
            interrupted: dict[str, Any] = {
                "job_id": jobid, "partition": partition, "final_state": last_state,
            }
            cancel_on_interrupt(
                exc, jobid,
                cancel=lambda j: self.cancel(j, cluster=cluster),
                query=lambda j: self._query_state(j, cluster=cluster)[0],
                terminal=_SACCT_TERMINAL_STATES,
                poll_interval=poll_interval,
                runner_metadata=interrupted,
                read_output=lambda: read_log_pair(
                    output_dir / f"slurm-{jobid}.out", output_dir / f"slurm-{jobid}.err",
                    metadata=interrupted,
                    lost_if_absent=(
                        output_dir / f"slurm-{jobid}.out", output_dir / f"slurm-{jobid}.err",
                    ),
                ),
            )
            raise

        # Deadline passed with the job still queued/running: cancel it, so it cannot
        # keep writing into a capsule the orchestrator is about to seal.
        cancel_outcome: dict[str, Any] = {}
        if last_state not in _SACCT_TERMINAL_STATES:
            cancel_outcome = cancel_after_deadline(
                jobid,
                cancel=lambda j: self.cancel(j, cluster=cluster),
                query=lambda j: self._query_state(j, cluster=cluster)[0],
                terminal=_SACCT_TERMINAL_STATES,
                poll_interval=poll_interval,
            )

        # 3. Read stdout/stderr files.
        stdout_path = output_dir / f"slurm-{jobid}.out"
        stderr_path = output_dir / f"slurm-{jobid}.err"
        log_metadata: dict[str, Any] = {}
        if last_state in _SACCT_TERMINAL_STATES:
            stdout_bytes, stderr_bytes = read_finished_logs(
                stdout_path, stderr_path, poll_interval=poll_interval, metadata=log_metadata
            )
        else:
            stdout_bytes, stderr_bytes = read_log_pair(
                stdout_path, stderr_path, metadata=log_metadata,
                lost_if_absent=(stdout_path, stderr_path),
            )

        runner_metadata: dict[str, Any] = {
            "job_id": jobid,
            "partition": partition,
            "final_state": last_state,
            "sacct_exit_code": exit_code_str,
        }
        # ADR-0307: sbatch names the cluster only on a multi-cluster setup;
        # record it when it did, never otherwise.
        if parsable_cluster:
            runner_metadata["cluster"] = parsable_cluster

        runner_metadata.update(cancel_outcome)
        runner_metadata.update(log_metadata)
        if last_state not in _SACCT_TERMINAL_STATES:
            error = f"sacct still reports state {last_state!r} after {timeout}s"
            if state_lost:
                # The last state read is not what the job is doing now.
                runner_metadata.update(final_state="UNKNOWN", last_state_read=state_read)
                error = (
                    f"the state of job {jobid} could not be read for "
                    f"{UNKNOWN_STATE_LIMIT_S:.0f}s (last state read: {state_read or 'none'}); "
                    "its outcome is unknown"
                )
                if not cancel_outcome.get("cancelled"):
                    error += " and it may still be running; check `squeue`"
            return RunnerJobResult(
                exit_code=124, runner_status="timeout",
                stdout=stdout_bytes, stderr=stderr_bytes,
                runner_error=error,
                runner_metadata=runner_metadata,
            )

        if command_not_run(spec.capsule_dir) and last_state == "FAILED":
            return RunnerJobResult(
                exit_code=NOT_RUN_EXIT, runner_status="failed_setup",
                stdout=stdout_bytes, stderr=stderr_bytes,
                runner_error=NOT_RUN_ERROR,
                runner_metadata=runner_metadata,
            )

        # Energy receipt (ADR-0093 §A2): on completion, query sacct for the
        # measured per-job ConsumedEnergyRaw and record an sacct_energy receipt
        # into the capsule. Best-effort / fail-open — never breaks the run.
        try:
            if self._capture_energy(jobid, spec, cluster=cluster):
                runner_metadata["energy_receipt"] = "sacct_energy"
        except Exception:  # noqa: BLE001 — energy capture must never fail the run
            logger.warning("energy capture raised for job %s", jobid, exc_info=True)

        # sacct ExitCode format is "<workload>:<signal>".  The terminal STATE is
        # authoritative, not the workload half: a job killed by a signal reports
        # "0:15", whose workload half is 0 even though the job never completed.
        # Trusting that half sealed `status: success` for cancelled, timed-out
        # and OOM-killed jobs alike (B10) — `orchestrator.py` derives
        # `status = "success" if exit_code == 0`, so this value is the whole seal.
        workload_exit = 0
        signal_num = 0
        if exit_code_str and ":" in exit_code_str:
            raw_workload, _, raw_signal = exit_code_str.partition(":")
            try:
                workload_exit = int(raw_workload)
            except ValueError:
                workload_exit = 0
            try:
                signal_num = int(raw_signal)
            except ValueError:
                signal_num = 0

        succeeded = last_state in _SACCT_SUCCESS_STATES
        if not succeeded and workload_exit == 0:
            # Report the signal via the POSIX 128+N convention when SLURM
            # recorded one, so the capsule preserves *how* the job died.
            workload_exit = 128 + signal_num if signal_num else 1

        # Only FAILED without a signal is a workload that ran to its own end; a time
        # limit, a cancel, preemption or a node failure can all report "0:0".
        killed = not succeeded and (bool(signal_num) or last_state != "FAILED")
        return RunnerJobResult(
            exit_code=workload_exit,
            runner_status="killed" if killed else "completed",
            stdout=stdout_bytes, stderr=stderr_bytes,
            runner_error=(
                f"job {jobid} terminated in state {last_state} "
                f"(sacct ExitCode {exit_code_str})"
                if killed
                else None
            ),
            runner_metadata=runner_metadata,
        )
