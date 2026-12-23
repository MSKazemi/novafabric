---
section: Fixed
---

- **The audit routes use far less memory on large runs.** The audit scan, in `nova audit` and
  `nova serve`, reads record files a line at a time, and no longer splits a record at a Unicode line
  separator inside one of its strings. A shared server now answers 413 from
  `/api/compliance/audit/coverage`, `/report` and `/bundle` for a record over `--max-diff-bytes`,
  and from `/bundle` when the run files it would carry are over that limit together. `nova audit
  bundle` has no such limit, and a local server has only the limits you set.
