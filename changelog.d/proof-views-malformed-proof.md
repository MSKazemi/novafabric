---
section: Fixed
---
- The dashboard API's redaction-proof and secret-scan views answer 422 with a
  fixed message for a `redaction-proof.json` that is not a well-formed proof,
  instead of an internal error.
