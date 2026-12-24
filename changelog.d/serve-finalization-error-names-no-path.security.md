---
section: Security
---

- **Three `nova serve` answers no longer repeat an internal error text** (works today). `finalization_error` in the
  answer to an OTLP trace import quoted the exception, so a full disk or a failed seal showed server paths and
  configuration to the exporter; it now names the capsule and an error reference, and the reason is in the server
  log and in the capsule's `metadata.finalization_error`. A score for a sealed capsule whose stored scores cannot be
  read, also on `nova server`, and an audit report check that fails for a reason outside the report answer the same way.
