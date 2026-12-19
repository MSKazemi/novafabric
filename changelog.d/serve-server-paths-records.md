---
section: Security
---

- **Audit records and run answers follow the same server-path rule.** Below `admin`,
  `nova serve` now also shortens the paths in audit-trail and policy-decision answers (the
  stored log is unchanged), in `capsule_path` of the run listings, run detail, live stream and
  assurance check, and in the ledger, replayability, compliance-report, AI-BOM and
  knowledge-graph answers. The dashboard's copyable commands keep a leading `~/` unquoted.
