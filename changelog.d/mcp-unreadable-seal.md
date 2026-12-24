---
section: Fixed
---

- **The MCP evidence server says when it may not read a capsule's seal (experimental).** With a `.seal` directory the
  server has no permission to open, `get_capsule_summary`, `get_capsule_lineage`, `diff_capsules` and
  `verify_capsule` answered `internal_error`. The first three now answer `capsule_unreadable` and name the seal;
  `verify_capsule` answers `valid: false` with "the seal cannot be read". A `capsule.yaml` that links into such a
  directory no longer stops `verify_capsule` either.
