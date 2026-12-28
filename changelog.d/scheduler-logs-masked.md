---
section: Security
---

- **Custom maskers and `--pii-subject` now apply to every text file a capsule keeps.** With
  `slurm`, `pbs` or `lsf`, the raw job log files and the kept `.pbs` job script inside the capsule
  were read by the built-in secret rules only, so a value that only your masker or
  `--pii-subject` matches could stay in them in clear text. The same held for other files a
  workload wrote into the capsule directory, and after a failed masking step or
  `nova doctor --recover`, which now withhold these files too. A text file over 64 MiB is now
  masked a line at a time instead of being skipped by maskers or withheld by `--pii-subject`.
  Masked energy receipts still pass `nova energy verify`. A read-only folder in a capsule no
  longer stops the masking.
  Check capsules from scheduled runs made with `--masker`, `--masking-config`,
  `.novafabric/masking.yaml` or `--pii-subject` before you share them.
