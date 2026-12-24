---
section: Fixed
---

- **A report from captured events says when the token counts of a call are not the whole
  (experimental).** `nova capture --emit-spool` sent the counts of a stream that was cut like those
  of a finished one, so the DuckDB cost report and the cost hotspots of `nova insights` showed them as
  complete. The event now has `payload.usage_incomplete: true`, and such a call is counted in
  `calls_without_tokens` and `calls_without_usage`. The field is optional: an event without it is
  read as before.
