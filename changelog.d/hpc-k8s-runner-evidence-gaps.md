---
section: Fixed
---

- **The batch and Kubernetes runners say when a job's output was lost.** A finished SLURM, PBS or LSF
  job whose log file never appears, and a Kubernetes run whose `kubectl logs` fails, used to leave
  empty output and no note. The capsule now records `metadata.workload_output: incomplete` and
  `outputs/stderr.txt` names what is missing. Tested with stubbed schedulers, not a live cluster.
- **The SLURM runner refuses to start while `SBATCH_ARRAY_INX` is set.** It submitted a job array
  whose tasks all wrote into one capsule. Unset the variable, or run `nova capture` in each task.
- **PBS and LSF jobs get an absolute capsule path.** With a relative `-o` directory, a workload that
  changed directory lost its capture.
