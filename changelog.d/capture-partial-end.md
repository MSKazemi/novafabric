---
section: Fixed
---

- **Capture removes the unfinished end of a cut output.** A stdout or stderr cut at the 64 MiB cap, or
  left by a workload that was stopped (timeout, kill, interrupt, exit 137 or 143, a failed read),
  could end in part of a secret value, which the secret scan did not recognise. That end is now
  removed after the secret scan, the maskers and `--pii-subject` have run, so what they mask, drop or
  withhold does not change. Where one of them rewrote part of it, the output is cut back to where its
  line began, which can remove the rest of that line; earlier lines are kept. With maskers or `--pii-subject` the whole
  unfinished line is removed. The cap line counts the removed bytes, and a stopped run that lost such
  an end is marked `metadata.workload_output: incomplete`. Under Slurm, LSF and PBS the job's end is
  found before the report or note the scheduler appends to the same file, and that text is kept. See the
  [CLI reference](docs/cli-reference.md#nova-capture-cmd) for the limits.
