---
section: Fixed
---

- **The console no longer reads a damaged `facets` as "nothing recorded".** When `facets` in
  `capsule.yaml` is not a mapping, the embodied, frontier-safety and science-provenance read
  operations now refuse the capsule as unusable (HTTP 422).
