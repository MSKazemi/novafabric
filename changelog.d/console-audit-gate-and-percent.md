---
section: Fixed
---

- **The console compliance audit now says whether the gate passed** (experimental). The decision is
  that of `nova audit map` (no control missing and no finding that blocks), which `POST
  /api/compliance/audit/report` now answers as `gate_passed`. It coloured the score green from 80%
  up whatever else was wrong, so a run whose seal does not verify could show a green 100%. It now
  colours the score by the gate, lists the findings, and a profile with no captured evidence reads
  "not scored" instead of 0%. When no control could be scored, the panel and `nova audit map` say
  that nothing was scored and the gate was not applied; the exit code is unchanged.
- Console scores no longer round up to 100%: 199 of 200 protected fields now reads as 99%, in the
  redaction X-ray, the audit scores, the NIST AI RMF export, the trust radar and replay similarity.
