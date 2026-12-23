---
section: Fixed
---

- `nova export-retention` (experimental) no longer reports `trusted_timestamp` as `complete`
  for a token it never checked against the bundle's data. The token's signature and
  `messageImprint` must now verify over `attestations/run.intoto.json`; otherwise the row is
  `partial` with the reason. The TSA's identity is still not checked (no trust anchor).
