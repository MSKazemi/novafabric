---
section: Fixed
---

- **A removed seal is also looked for in the logs under `previous_merkle_dbs`** (works today). On a
  host that had moved to a new log, a capsule sealed before the move could lose its `.seal/` without a
  trace: `nova assure` passed it and exports took it. Now it is `seal_invalid`, and exports refuse it
  (`seal_removed`). A previous log that cannot be read, or is in Postgres, is reported as not checked.
  `nova assure` exits `1` (`unverifiable`) for a capsule without a seal when a listed log is not there.
