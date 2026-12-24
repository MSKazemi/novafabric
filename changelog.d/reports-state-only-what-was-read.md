---
section: Fixed
---

- `nova export-ropa` no longer fills in a processing purpose, a legal basis
  (`legitimate_interests`) or data-subject categories nobody declared, and no longer
  reads a missing or unreadable PII manifest as "no personal data". Those fields are
  listed in `missing_fields` and the entry is `partial`. Through the CLI and the API, which
  take only the controller name and contact, every entry is therefore `partial`.
- `nova export-nist-rmf` no longer rates a run `low` risk when nothing was measured
  (no eval or regression result); the rating is at most `medium`.
- A safety case no longer treats `completeness.json` as `SUPPORTED` when it is for another
  run (`CONTESTED`) or counts no event (`UNKNOWN`).
