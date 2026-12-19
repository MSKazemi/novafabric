---
section: Fixed
---
- The dashboard API's redaction-proof and secret-scan views answer 422 with a
  fixed message for a `redaction-proof.json` that is not a well-formed proof,
  instead of an internal error.
- Both views also refuse a proof holding a finding with no known severity, as
  `nova scan-secrets` does, so such a finding cannot pass a `fail_on` gate.
