---
section: Security
---

- **Four console reads apply the limits and rules that the other reads have.** A stored record that
  cannot be used is named in the server log by its error class only, without the stored text. The
  `jobs-status` read refuses a job stored in over 4 MiB with 413 before loading it. `comment-list`
  and `eval-score-list` apply your token's `capsule.yaml` read limit before they check the seal. The
  reads that check a seal now declare the NovaSeal log among the stores they read.
