---
section: Fixed
---

- **A removed seal is also looked for in the logs under `previous_merkle_dbs`** (works today). On a
  host that had moved to a new log, a capsule sealed before the move could lose its `.seal/` without a
  trace: `nova assure` passed it and exports took it. Now it is `seal_invalid`, and the exports that check the
  seal refuse it (`seal_removed`). When a previous log cannot be read, or is in Postgres, `nova verify` and
  `nova assure` say that it was not checked; exports go on and do not say it. When a listed log is not there,
  `nova assure` exits `1` (`unverifiable`) for a capsule without a seal, and those exports refuse it
  (`seal_config_unusable`).
