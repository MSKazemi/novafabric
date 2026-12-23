---
section: Fixed
---

- **`nova serve` no longer answers three kinds of bad input with `500`.** A refused request body
  holding `Infinity`, `NaN`, a lone surrogate or very deep nesting gets its `422`; a path too long
  for the filesystem gets `404`; a damaged `capsule.yaml` on the forensics timeline gets `422`.
