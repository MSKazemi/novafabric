---
section: Changed
---

- **A replay request with mode `dry_run` used to run the replay; it now only plans it, and
  unknown modes are refused.** `POST /v0/replays` with `dry_run` now does what
  `nova replay --dry-run` does, so the captured command is not run. `shadow` was never
  implemented and now answers 400; the accepted modes are `forensic`, `mocked` and `dry_run`.
