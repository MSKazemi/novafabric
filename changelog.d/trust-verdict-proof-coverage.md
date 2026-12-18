---
section: Fixed
---

- **Evidence the seal does not cover** (works today). `nova assure` no longer reports PASS on a file
  added or changed after sealing: the check reports SKIP, insufficient evidence. A
  `redaction-proof.json` the seal does not cover is not counted elsewhere either: the trust radar
  scores it as unusable, `nova scan-secrets --fail-on` exits non-zero, the EU AI Act export says
  `not_covered_by_seal`, and `nova export-evidence` and `nova export-blob` refuse the capsule unless
  `--allow-unsafe-skips` is given.
