---
section: Fixed
---
- `nova export-hipaa-proof` now reads the capture's own `redaction-proof.json`. A redaction
  counts toward a Safe Harbor category only when its rule is named for one; credential
  redactions are reported in `limitations` and count toward none.
