---
section: Added
---

- **A label or `latest` that points at an archived version now says so** (experimental). `nova label set`, `get`, `list`,
  `status`, `propose-move` and `approve-move` print `(archived)` after the version, and the `--json` output
  of `get`, `list` and `status` carries `target_status`. The note about `latest` in `nova inspect`, `nova
  diff`, `nova asset diff` and the asset API routes says it too. What a label or `latest` resolves to is
  unchanged.
