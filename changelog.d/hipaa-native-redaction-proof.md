---
section: Fixed
---
- `nova export-hipaa-proof` now reads the capture's own `redaction-proof.json`. A redaction
  or mask counts toward a Safe Harbor category only when its rule or masker pattern is named
  for one (the email masker's `email-address`, for example); credential redactions are
  reported in `limitations` and count toward none.
