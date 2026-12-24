---
section: Fixed
---

- **A `.seal` that cannot be read is a failed seal everywhere** (works today). With a file, a FIFO or a
  socket at `.seal`, or a seal without read permission, `nova verify` ended with a
  traceback (exit 1), and `--json` printed no JSON. It now reports the capsule as sealed and not valid, says why, and
  still exits 1. A directory in
  the capsule that can be listed but not entered gives a verdict too. `nova trust-radar --capsule` and the
  dashboard's radar no longer show such a capsule, or one with a dangling link at `.seal`, as unsealed on a
  host whose seal log does not know it. The dashboard's verify route gives the reason, and no longer answers
  500 for an unreadable `.seal`. See [the reference](docs/cli-reference.md#nova-verify-capsule).
