"""PBS Torque / OpenPBS runner (ADR-0025 Runners.5).

Runs the captured workload as a PBS batch job via ``qsub``, polls
``qstat -f`` for completion, and reads stdout/stderr from the job's
output files. The capsule directory MUST be on a filesystem shared
between the submit node and the compute node — typically the cluster's
home or scratch filesystem (NFS, Lustre, GPFS, etc.). The runner does
NOT rsync artifacts; it relies entirely on the shared FS.

This implementation follows the same pattern as :class:`SlurmRunner`:
1. Write a PBS job script to a temporary file inside the capsule dir.
2. Submit it on ``qsub``'s stdin and parse the returned job ID. The file in the
   capsule dir is a masked copy: it is on a shared filesystem and gets sealed.
3. Poll ``qstat -f <job_id>`` until the job enters a terminal state.
4. Read per-job stdout/stderr files written by PBS.

Wire-level capture is enabled by the same sitecustomize injection used
by SlurmRunner: ``sitecustomize.py`` is materialized in the capsule dir
(shared FS) and picked up via PYTHONPATH at compute-node Python startup.

PBS job-state reference (``qstat -f`` → ``job_state``):
    R  — Running
    Q  — Queued (waiting for resources)
    H  — Held
    S  — Suspended
    E  — Exiting (job script finalising)
    C  — Completed (terminal)
    F  — Finished (OpenPBS — terminal, treated as Completed)
    W  — Waiting (deferred execution)

Unit tests use mocked subprocess so they pass without a live PBS cluster.
Live-cluster validation is a separate acceptance gate (see ROADMAP).
"""
from __future__ import annotations

import functools
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from novafabric.capture.secrets import mask_secret_flag_values
from novafabric.runners._env import scrub_client_output, shell_safe_env
from novafabric.runners._local import _incomplete
from novafabric.runners._options import coerce_str_dict, directive_value
from novafabric.runners._poll import (
    LOG_SETTLE_POLLS,
    NOT_RUN_ERROR,
    NOT_RUN_EXIT,
    cancel_after_deadline,
    cancel_on_interrupt,
    cancel_submit_on_interrupt,
    cancel_unconfirmed,
    command_not_run,
    enter_submit_dir,
    jittered_sleep,
    pbs_walltime_s,
    read_finished_logs,
    read_log_pair,
    wait_timeout_s,
)
from novafabric.runners._sitecustomize import HOOK_LOADER as _HOOK_LOADER
from novafabric.runners._types import RunnerJobResult, RunnerJobSpec

logger = logging.getLogger(__name__)

# PBS qstat -f job_state values that are terminal.
#: Not a PBS code: the server answered that it does not know the job. OpenPBS keeps no
#: finished job unless ``job_history_enable`` is set (off by default), and Torque drops
#: one after ``keep_completed``, so this is how a finished job normally looks there.
_PBS_UNKNOWN_JOB = "UNKNOWN"
_PBS_TERMINAL_STATES = {"C", "F", _PBS_UNKNOWN_JOB}  # Completed / Finished (OpenPBS)

#: OpenPBS's ``JOB_EXEC_KILL_*`` codes: the job ran and MOM killed it at a limit
#: (https://github.com/openpbs/openpbs/blob/master/src/include/job.h). Torque's own
#: limit codes (-10 to -12) mean something else on OpenPBS, so they are not named.
_PBS_LIMIT_KILLS = {
    -24: "ncpus (burst)", -25: "ncpus (sum)", -26: "vmem", -27: "mem", -28: "cput",
    -29: "walltime",
}

#: ``qstat``'s exit status for ``PBSE_UNKJOBID`` (15001), as the shell sees it.
_QSTAT_UNKNOWN_JOB_EXIT = 15001 & 0xFF

# qsub output: "12345.hostname" or plain "12345"
_QSUB_JOBID_RE = re.compile(r"(\d+(?:\.\S+)?)")

# qstat -f field: "    job_state = R"
# ``-f`` text (``job_state = R``) or Torque's ``-x`` XML (``<job_state>C</job_state>``).
# OpenPBS prints ``Exit_status`` and Torque ``exit_status``: match either case.
_QSTAT_STATE_RE = re.compile(r"job_state(?:\s*=\s*|>)([^\s<]+)")
_QSTAT_EXIT_RE = re.compile(r"exit_status(?:\s*=\s*|>)([^\s<]+)", re.IGNORECASE)

#: PBS job script template.  All placeholders filled by PBSRunner._build_script().
_PBS_SCRIPT_TEMPLATE = """\
#!/bin/bash
#PBS -N {job_name}
#PBS -l nodes={nodes}:ppn={ppn}
#PBS -l walltime={walltime}
#PBS -q {queue}
#PBS -o {log_dir}/stdout.{run_id}.log
#PBS -e {log_dir}/stderr.{run_id}.log
#PBS -r n
{forward_pythonpath}
{enter_dir}

{extra_exports}# NovaFabric sitecustomize injection — enables wire-level capture on compute node
export PYTHONPATH={sitecustomize_dir}${{PYTHONPATH:+":$PYTHONPATH"}}
export NOVAFABRIC_CAPSULE_DIR={capsule_dir}
export NOVAFABRIC_SPAN_ID={span_id}

{command}
nf_status=$?
echo "$nf_status" > {status_file}
exit "$nf_status"
"""


class PBSRunner:
    """Run the captured workload as a PBS Torque / OpenPBS batch job.

    Required ``runner_options``:

    - ``queue`` (str) — PBS queue to submit to (``-q``). Default: ``"default"``.

    Optional ``runner_options``:

    - ``nodes`` (int) — number of nodes (``-l nodes=N``). Default 1.
    - ``ppn`` (int) — processors per node (``-l nodes=N:ppn=M``). Default 1.
    - ``walltime`` (str) — wall-clock limit in ``HH:MM:SS`` format (``-l walltime=``).
      Default ``"01:00:00"``. If ``spec.timeout_s`` is set and ``walltime`` is
      not explicitly provided, the timeout is converted to HH:MM:SS automatically.
    - ``job_name`` (str) — PBS job name (``-N``). Default: ``"nf-{run_id[-12:]}"``.
    - ``poll_interval_s`` (float) — qstat poll interval in seconds. Default 30.0.
    - ``output_dir`` (str) — directory for stdout/stderr logs. Default: capsule dir.
    - ``extra_env`` (dict or ``"K=V,K2=V2"``) — variables exported in the job
      (ADR-0311). They travel in the job script on ``qsub``'s stdin, never in argv;
      the copy kept in the capsule has their values masked.

    **Required preconditions** (not verified — the job will fail loudly if wrong):
    - ``capsule_dir`` must be on a shared filesystem visible to every PBS compute node.
    - The compute node environment must have ``novafabric`` importable (same venv
      or a container that includes it).
    """

    name: str = "pbs"
    description: str = (
        "Run the captured workload as a PBS Torque / OpenPBS batch job. "
        "Requires a shared filesystem between submit node and compute nodes."
    )

    def __init__(
        self,
        *,
        qsub_bin: str = "qsub",
        qstat_bin: str = "qstat",
        qdel_bin: str = "qdel",
        qselect_bin: str = "qselect",
    ) -> None:
        self._qsub = qsub_bin
        self._qstat = qstat_bin
        self._qdel = qdel_bin
        self._qselect = qselect_bin

    # ------------------------------------------------------------------
    # Protocol implementation
    # ------------------------------------------------------------------

    def supports(self) -> tuple[bool, str]:
        """Return ``(True, "")`` if PBS tools are available, else ``(False, reason)``."""
        for tool in (self._qsub, self._qstat, self._qdel):
            if shutil.which(tool) is None:
                return False, f"`{tool}` binary not found on PATH"
        # A quick version probe to confirm qsub is functional.
        try:
            proc = subprocess.run(
                [self._qsub, "--version"],
                capture_output=True,
                timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"could not run `{self._qsub} --version`: {exc}"
        # Some PBS variants exit non-zero for --version but still print usable output.
        # We accept exit 0 or 1 as long as the binary ran.
        if proc.returncode not in (0, 1):
            return False, f"`{self._qsub}` returned unexpected exit code {proc.returncode}"
        return True, ""

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        opts = spec.runner_options or {}
        queue: str = str(opts.get("queue", "default")) if opts.get("queue") else "default"

        # Walltime: explicit option wins; then derive from spec.timeout_s.
        walltime_opt = opts.get("walltime")
        if isinstance(walltime_opt, str) and walltime_opt:
            walltime = walltime_opt
        elif spec.timeout_s is not None:
            walltime = _seconds_to_hms(int(spec.timeout_s))
        else:
            walltime = "01:00:00"

        job_name_opt = opts.get("job_name")
        # A name only this run has, so a job whose id never came back can still be
        # found (15 characters: the oldest PBS limit; the end of a run id is its
        # random part). A name the user chose is kept, and never used to cancel.
        own_name = (
            None if isinstance(job_name_opt, str) and job_name_opt else f"nf-{spec.run_id[-12:]}"
        )
        job_name = own_name or str(job_name_opt)

        output_dir_opt = opts.get("output_dir")
        output_dir = (
            Path(output_dir_opt)
            if isinstance(output_dir_opt, str) and output_dir_opt
            else spec.capsule_dir
        )
        # Directive values cannot be shell-quoted; refuse one that the directive
        # line would cut or extend, before anything is created or submitted.
        try:
            nodes = _count("nodes", opts.get("nodes"))
            ppn = _count("ppn", opts.get("ppn"))
            for option, value in (
                ("job_name", job_name), ("queue", queue), ("walltime", walltime),
                ("output_dir", str(output_dir)),
            ):
                directive_value(option, value)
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

        # 2. Build the PBS job script, and write the copy that stays in the capsule.
        try:
            extra_env = shell_safe_env(coerce_str_dict(opts.get("extra_env"), name="extra_env"))
        except ValueError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup", runner_error=str(exc)
            )
        span_id = spec.env.get("NOVAFABRIC_SPAN_ID", "0" * 16)
        status_path = spec.capsule_dir.absolute() / f".nova-exit.{spec.run_id}"
        render = functools.partial(
            _PBS_SCRIPT_TEMPLATE.format,
            job_name=job_name,
            nodes=nodes,
            ppn=ppn,
            walltime=walltime,
            queue=queue,
            log_dir=str(output_dir),
            run_id=spec.run_id,
            # Body lines are shell: quote every value, as SlurmRunner does.
            sitecustomize_dir=_shell_quote(str(spec.capsule_dir.absolute())),
            capsule_dir=_shell_quote(str(spec.capsule_dir.absolute())),
            span_id=_shell_quote(span_id),
            # Only a variable that is set: OpenPBS's qsub refuses the whole job
            # ("cannot send environment with the job") for a ``-v`` name that is not.
            forward_pythonpath=(
                "#PBS -v PYTHONPATH\n" if os.environ.get("PYTHONPATH") else ""
            ),
            status_file=_shell_quote(str(status_path)),
            # An unset variable counts as a failure: ``cd ""`` goes nowhere and succeeds.
            enter_dir=enter_submit_dir(
                '[ -n "$PBS_O_WORKDIR" ] && cd "$PBS_O_WORKDIR"', '"$PBS_O_WORKDIR"',
                spec.capsule_dir,
            ),
        )
        script_content = render(
            command=" ".join(_shell_quote(a) for a in spec.command),
            extra_exports=_exports(extra_env),
        )
        # The kept copy is sealed evidence on a shared filesystem: no secret values.
        recorded = render(
            command=" ".join(_shell_quote(a) for a in mask_secret_flag_values(spec.command)),
            extra_exports=_exports(dict.fromkeys(extra_env, "[REDACTED:extra_env]")),
        )
        script_path = spec.capsule_dir / f"nova-{spec.run_id[:8]}.pbs"
        try:
            # Escaped, not the raw bytes: a copy that is not UTF-8 would be scanned
            # as a binary, without the rules that mask a value by its name.
            script_path.write_text(recorded, errors="backslashreplace")
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127,
                runner_status="failed_setup",
                runner_error=f"Could not write PBS job script to {script_path}: {exc}",
            )

        # 3. Submit via qsub, which reads the script from stdin when none is named.
        scrub = functools.partial(scrub_client_output, command=spec.command, extra_env=extra_env)
        try:
            sub = subprocess.run(
                [self._qsub],
                # A path or argument that is not UTF-8 goes in as its own bytes.
                input=script_content.encode(errors="surrogateescape"),
                capture_output=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired as exc:
            # The server may have taken the job all the same: not "never started".
            cancelled = self._cancel_unconfirmed(own_name)
            return RunnerJobResult(
                exit_code=124,
                runner_status="timeout",
                stderr=scrub(exc.stderr or b""),
                runner_error=f"`qsub` timed out: {exc}; the job may have been submitted" + (
                    "" if cancelled["cancelled"] else
                    " and may still be running; check `qstat`"
                ),
                runner_metadata={
                    "queue": queue, **cancelled, **_incomplete("stdout", "stderr"),
                },
            )
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127,
                runner_status="failed_setup",
                runner_error=f"PBS (qsub) not available on this system: {exc}",
            )
        except (KeyboardInterrupt, SystemExit) as exc:
            cancel_submit_on_interrupt(
                exc, lambda: self._cancel_unconfirmed(own_name),
                terminal=_PBS_TERMINAL_STATES,
                runner_metadata={"queue": queue},
            )
            raise

        if sub.returncode != 0:
            return RunnerJobResult(
                exit_code=125,
                runner_status="failed_setup",
                stdout=scrub(sub.stdout),
                stderr=scrub(sub.stderr),
                runner_error="qsub submission failed; see stderr",
            )

        job_id = self._parse_job_id(sub.stdout.decode(errors="replace").strip())
        if not job_id:
            return RunnerJobResult(
                exit_code=125,
                runner_status="failed_setup",
                stdout=scrub(sub.stdout),
                stderr=scrub(sub.stderr),
                runner_error="could not parse job ID from qsub output",
            )

        # 4. Poll qstat -f until terminal state.
        timeout = wait_timeout_s(
            spec.timeout_s,
            pbs_walltime_s(walltime_opt) if isinstance(walltime_opt, str) else None,
        )
        deadline = time.monotonic() + timeout
        last_state = "Q"
        exit_status_str = ""

        try:
            while time.monotonic() < deadline:
                state, exit_status_candidate = self._query_state(job_id)
                if state is not None:
                    last_state = state
                    if exit_status_candidate:
                        exit_status_str = exit_status_candidate
                if last_state in _PBS_TERMINAL_STATES:
                    break
                jittered_sleep(poll_interval)
        except (KeyboardInterrupt, SystemExit) as exc:
            interrupted: dict[str, Any] = {
                "job_id": job_id, "queue": queue, "final_state": last_state,
            }
            cancel_on_interrupt(
                exc, job_id,
                cancel=self.cancel,
                query=lambda j: self._query_state(j)[0],
                terminal=_PBS_TERMINAL_STATES,
                poll_interval=poll_interval,
                runner_metadata=interrupted,
                read_output=lambda: read_log_pair(
                    *_log_paths(output_dir, spec.run_id), metadata=interrupted,
                    lost_if_absent=_log_paths(output_dir, spec.run_id),
                ),
            )
            raise

        # Deadline passed with the job queued/running: cancel it (capture-runners-04).
        cancel_outcome: dict[str, Any] = {}
        if last_state not in _PBS_TERMINAL_STATES:
            cancel_outcome = cancel_after_deadline(
                job_id,
                cancel=self.cancel,
                query=lambda j: self._query_state(j)[0],
                terminal=_PBS_TERMINAL_STATES,
                poll_interval=poll_interval,
            )

        # 5. Read stdout/stderr from the log files PBS wrote.
        # Named for this run (review capture-runners-18): a shared output_dir once
        # held one stdout.log every job wrote, so a run sealed another run's output.
        log_metadata: dict[str, Any] = {}
        if last_state in _PBS_TERMINAL_STATES:
            stdout_bytes, stderr_bytes = read_finished_logs(
                *_log_paths(output_dir, spec.run_id),
                poll_interval=poll_interval, metadata=log_metadata,
            )
        else:
            stdout_bytes, stderr_bytes = read_log_pair(
                *_log_paths(output_dir, spec.run_id), metadata=log_metadata,
                lost_if_absent=_log_paths(output_dir, spec.run_id),
            )

        # The server forgot the job, and its exit status with it: use the one the job
        # script recorded. A job that was killed or deleted recorded none, and the file
        # can also be missing here after a success, so none is not proof of a kill.
        if last_state == _PBS_UNKNOWN_JOB and not exit_status_str:
            exit_status_str = _recorded_exit_status(status_path, poll_interval)
        try:
            status_path.unlink(missing_ok=True)  # not evidence: keep it out of the seal
        except OSError:
            pass

        runner_metadata: dict[str, Any] = {
            "job_id": job_id,
            "queue": queue,
            "final_state": last_state,
            "pbs_exit_status": exit_status_str,
            **cancel_outcome,
            **log_metadata,
        }

        if last_state not in _PBS_TERMINAL_STATES:
            return RunnerJobResult(
                exit_code=124,
                runner_status="timeout",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=(
                    f"qstat still reports state {last_state!r} after {timeout}s"
                ),
                runner_metadata=runner_metadata,
            )

        # A forgotten job that ran nothing recorded no status, only the marker.
        if command_not_run(spec.capsule_dir) and exit_status_str in ("", str(NOT_RUN_EXIT)):
            return RunnerJobResult(
                exit_code=NOT_RUN_EXIT,
                runner_status="failed_setup",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=NOT_RUN_ERROR,
                runner_metadata=runner_metadata,
            )

        # The exit status is the only evidence of how the job ended: "C" / "F" say
        # that it left the queue, and a job deleted before it ran gets there too,
        # with none recorded.
        try:
            workload_exit = int(exit_status_str)
        except ValueError:
            if last_state == _PBS_UNKNOWN_JOB:
                # Neither the server nor the job script says how it ended. A successful
                # job looks the same when its status file could not be written, or is
                # not visible here yet.
                error = (
                    f"PBS no longer knows job {job_id} and {status_path.name} was not found "
                    "in the capsule directory; its outcome is unknown (it may have "
                    "succeeded, been killed, or been deleted before it ran)"
                )
                logger.warning("%s", error)
                return RunnerJobResult(
                    exit_code=1,
                    runner_status="unknown",
                    stdout=stdout_bytes,
                    stderr=stderr_bytes,
                    runner_error=error,
                    runner_metadata=runner_metadata,
                )
            return RunnerJobResult(
                exit_code=1,
                runner_status="killed",
                stdout=stdout_bytes,
                stderr=stderr_bytes,
                runner_error=(
                    f"job {job_id} ended in state {last_state} without an exit status "
                    "(for example killed, or deleted before it ran)"
                ),
                runner_metadata=runner_metadata,
            )

        # Outside 0-255 the status is PBS's own: negative means it could not run
        # the job or killed it at a limit, 256+N that signal N killed it. Neither fits a
        # process exit code.
        runner_status, runner_error = "completed", None
        if workload_exit < 0 or workload_exit >= 256:
            if workload_exit in _PBS_LIMIT_KILLS:
                cause = f"killed for exceeding its {_PBS_LIMIT_KILLS[workload_exit]} limit"
            elif workload_exit < 0:
                cause = "PBS could not run the job"
            else:
                cause = f"killed by signal {workload_exit - 256}"
            runner_status = "killed"
            runner_error = f"job {job_id}: PBS exit status {workload_exit} ({cause})"
            workload_exit = 1 if workload_exit < 0 else 128 + workload_exit - 256

        return RunnerJobResult(
            exit_code=workload_exit,
            runner_status=runner_status,
            runner_error=runner_error,
            stdout=stdout_bytes,
            stderr=stderr_bytes,
            runner_metadata=runner_metadata,
        )

    def _cancel_unconfirmed(self, job_name: str | None) -> dict[str, Any]:
        """Cancel the job an unfinished ``qsub`` may have submitted; the outcome."""
        if job_name is None:
            return {"cancelled": False, "cancel_error": "the job_name option may not be unique"}
        return cancel_unconfirmed(
            job_name,
            find_argv=[self._qselect, "-N", job_name],
            env=None,
            cancel=self.cancel,
            query=lambda j: self._query_state(j)[0],
            terminal=_PBS_TERMINAL_STATES,
        )

    def cancel(self, job_id: str) -> None:
        """Cancel a running PBS job via ``qdel``.

        Raises :class:`subprocess.CalledProcessError` if qdel fails.
        """
        subprocess.run(
            [self._qdel, job_id],
            capture_output=True,
            check=True,
            timeout=15,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_job_id(self, qsub_output: str) -> str:
        """Extract the PBS job ID from qsub stdout.

        PBS prints the job ID on a single line, e.g.:
            ``12345.headnode.example.com``
        or simply ``12345``.  We return the full token as-is so callers
        can pass it unchanged to qstat/qdel.
        """
        # qsub output may have trailing whitespace; clean up.
        token = qsub_output.strip()
        if not token:
            return ""
        m = _QSUB_JOBID_RE.match(token)
        return m.group(1) if m else ""

    def _query_state(self, job_id: str) -> tuple[str | None, str]:
        """Call ``qstat -f <job_id>`` and parse job_state / exit_status.

        Returns ``(state, exit_status_str)`` where ``state`` is one of
        the single-char PBS job state codes (R, Q, C, E, H, S, F, W) or
        ``None`` if qstat failed / did not recognise the job.

        OpenPBS shows a *finished* job only with ``qstat -x`` — ``-f`` errors
        "Job has finished, use -x or -H" — so a failed ``-f`` is retried as
        ``-x -f`` (review capture-runners-19). On Torque ``-x`` means XML, which
        the parser reads too.

        :data:`_PBS_UNKNOWN_JOB` when the server says it does not know the job. A
        client that could not reach the server says something else, and is ``None``.
        """
        unknown = False
        for argv in ([self._qstat, "-f", job_id], [self._qstat, "-x", "-f", job_id]):
            try:
                proc = subprocess.run(argv, capture_output=True, timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                return None, ""
            if proc.returncode == 0:
                state, exit_status = self._parse_status(proc.stdout.decode(errors="replace"))
                if state is not None:
                    return state, exit_status
            elif (
                proc.returncode == _QSTAT_UNKNOWN_JOB_EXIT
                or b"unknown job id" in (proc.stderr or b"").lower()
            ):
                unknown = True
        return (_PBS_UNKNOWN_JOB if unknown else None), ""

    def _parse_status(self, qstat_output: str) -> tuple[str | None, str]:
        """Parse ``qstat -f`` output and return ``(state, exit_status)``."""
        state: str | None = None
        exit_status = ""

        m_state = _QSTAT_STATE_RE.search(qstat_output)
        if m_state:
            state = m_state.group(1).strip()

        m_exit = _QSTAT_EXIT_RE.search(qstat_output)
        if m_exit:
            exit_status = m_exit.group(1).strip()

        return state, exit_status


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------


def _log_paths(output_dir: Path, run_id: str) -> tuple[Path, Path]:
    """This run's stdout and stderr log files (the ``#PBS -o`` / ``-e`` targets)."""
    return output_dir / f"stdout.{run_id}.log", output_dir / f"stderr.{run_id}.log"


def _recorded_exit_status(path: Path, poll_interval: float) -> str:
    """The exit status the job script wrote to *path*; ``""`` when there is none.

    Waits a little for the file, as for the job's logs (a shared filesystem's cache).
    """
    for attempt in range(LOG_SETTLE_POLLS):
        if attempt:
            jittered_sleep(min(poll_interval, 1.0))
        try:
            # The workload can write here: never follow a link or block on a FIFO.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                text = os.read(fd, 16).decode(errors="replace").strip()
            finally:
                os.close(fd)
        except OSError:
            continue
        if text.isdecimal():
            return text
    return ""


def _exports(env: dict[str, str]) -> str:
    """``export NAME=value`` lines for names already checked by ``shell_safe_env``."""
    return "".join(f"export {k}={_shell_quote(v)}\n" for k, v in env.items())


def _shell_quote(arg: str) -> str:
    """POSIX-shell quoting (``shlex.quote``, as SlurmRunner and LSFRunner).

    The job's shell sees each argument verbatim, as the local runner's ``exec`` does:
    ``$``, backticks, ``;`` and ``&`` are neither expanded nor executed.
    """
    return shlex.quote(arg)


def _count(name: str, raw: object) -> int:
    """A ``nodes`` / ``ppn`` option as a count: 1 when unset, else an integer >= 1."""
    if raw is None or raw == "":
        return 1
    try:
        count = int(str(raw))
    except ValueError:
        count = 0
    if count < 1:
        raise ValueError(f"{name} must be an integer of at least 1, got {raw!r}")
    return count


def _seconds_to_hms(total_seconds: int) -> str:
    """Convert seconds to ``HH:MM:SS`` walltime format used by PBS."""
    hours, remainder = divmod(max(0, total_seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
