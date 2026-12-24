---
section: Fixed
---

- **`nova restore` puts the audit log back into the configured file.** When
  `NOVAFABRIC_AUDIT_LOG_PATH` named a file not called `audit.jsonl`, restore wrote `audit.jsonl`
  beside it. The configured log stayed as it was or missing, crypto-shred replay could find
  nothing to replay, and the restore still reported success. A live log at that path is now
  protected like any other: refused without `--force`, moved aside with it. If you restored such a
  deployment before, check for a stray `audit.jsonl` next to your log and restore the set again.
