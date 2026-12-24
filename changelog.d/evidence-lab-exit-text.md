---
section: Fixed
---

- **The EvidenceLab README says where each failure is recorded.** It said that every named failure is
  also in the report. A run that finishes and is then refused (`E_CHECK_UNEXPECTED`,
  `E_PROOF_REQUIRED`) names its code only on stderr; the README now says which report fields hold the
  reason.
