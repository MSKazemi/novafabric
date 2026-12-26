---
section: Fixed
---

- **The console no longer shows these as a pass** (works today). A knowledge-graph audit that
  could not read the graph is shown as failed, not as "No issues found", and its node, edge and
  zero-call counts are the ones the server sends. The secret scan of a run is not "Clean" when
  the seal does not verify or does not cover the redaction proof. A trace span with no recorded
  status is shown as unknown, not as a success.
