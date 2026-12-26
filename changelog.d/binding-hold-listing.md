---
section: Fixed
---

- **The legal hold of a retention binding can be seen before a delete is refused** (experimental).
  A binding with `legal_hold: true` kept what it matched, but no listing showed it.
  `nova retention explain` now names the bindings that hold a capsule, and `nova hold list` and
  `GET /api/holds` list holding bindings apart from the registry holds. A retention policy that
  cannot be read is reported as unknown, not as "no holds". The new output fields are
  `binding_holds` and `binding_holds_unknown`; existing fields and exit codes do not change. The
  dashboard's Holds tab does not show binding holds yet.
