---
section: Fixed
---
- The dashboard API's run file, energy, ledger, redaction-proof and redaction x-ray answers
  now say when the capsule's seal does not verify (`seal_status`, `seal_reason`). The ledger
  is not `ok` then, and the x-ray reports no coverage.
