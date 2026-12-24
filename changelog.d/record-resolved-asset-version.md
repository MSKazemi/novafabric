---
section: Added
---

- **A run can record which prompt or tool version it resolved** (experimental). Under `nova capture`,
  `record.asset("prompt:triage@production")` writes the concrete version and content hash behind the
  label to `assets.jsonl` and adds a `consumed` lineage edge to that version. A reference that does
  not resolve is recorded as `unknown`. No asset content is written.
