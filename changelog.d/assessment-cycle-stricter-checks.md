---
section: Security
---

- **An assessment-cycle comparison is strict about what it accepts and escapes what it prints**
  (experimental). The new `nova diff --cycles` needs `--public-key` for the cycle files and
  `--bundle-key` for the bundles; a key counts only for the use it is given for. The command and the
  Python function `diff_cycles` refuse a bundle when a run in it did not start and finish inside
  its cycle's `period_start` to `period_end`, and a cycle file when one of its signatures is not
  from a trusted signer or the signed statement has another type. An expected third-party report
  without a digest is a gap. Text output, and the command's `--json`, escape control characters.
  `sign_cycle` leaves unset fields out and refuses a manifest too large to read back. Cycle files
  signed with an earlier release still read.
