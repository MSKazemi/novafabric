---
section: Fixed
---

- **The NIST AI RMF report no longer averages a count as a score.** MG-2.2, the number of
  redaction records, was in the MANAGE mean, so MANAGE and the overall score could exceed 1 and a
  run with more personal data could get a better `risk_level`. MG-2.2 is still reported, now with
  `unit: "count"`, and is in no score. Export again any report made from a capsule with redaction
  records.
- **The console's NIST AI RMF panel draws the function scores again.** It read metric fields the
  server does not send, so it showed no bar. `POST /api/compliance/export/nist-rmf` now also returns
  `govern_score`, `map_score`, `measure_score` and `manage_score`, and the panel draws those and
  shows the count apart from them.
