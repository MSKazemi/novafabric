---
section: Fixed
---

- **Airflow `NovaCaptureOperator`: a capsule folder that cannot be read no longer fails the task or
  stops the command.** A stale mount or a permission error on the capsule root raised before the
  command ran, so it never ran; the same after the run failed a successful task, so a retry repeated
  its side effects. The command now runs once and the task follows its exit status, logs why, and
  references no capsule. The Airflow example is fixed the same way.
- **SLURM example `job.sbatch`: the payload runs when the capsule directory cannot be written.** It
  stopped before the payload. It now says so in the job's error file and runs without capture.
