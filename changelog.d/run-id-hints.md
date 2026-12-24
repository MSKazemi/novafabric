---
section: Fixed
---

- **The hints for `NOVAFABRIC_GLOBAL_RUN_ID` say what `nova capture` does with it.** The help of `nova new-run-id`, the
  `cli_cmd` and `note` of `GET /api/admin/new-run-id`, and the dashboard's copy button suggested the variable for a
  plain `nova capture`, which does nothing with it. They now suggest `nova capture --emit-spool` (experimental), whose
  spool events carry the ID, and say that the capsule does not. The dashboard's Capture tab no longer claims that
  `nova capture` writes one capsule per rank.
