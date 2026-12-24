---
section: Changed
---

- **Collector CI runs the Go tests under the `integration` build tag (developer tooling).** No workflow
  set the tag, so the spool crash-recovery, KMS-outage and signing-parity tests in
  `collector/tests/integration` ran only by hand. They need no external service.
