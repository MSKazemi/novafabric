---
section: Fixed
---

- **`nova server` lineage reads no longer answer an unknown ref as "nothing there".**
  `GET /v0/lineage/provenance` and `/blast-radius` find a local asset by its bare `name@version`,
  as `nova serve` and the command line do; the answer was an empty list. They and `/replay-chain`
  add `known`: `true`, `false` for a ref the graph does not hold, or `null`. An unknown ref is
  still a 200 with an empty list. `null` is what a caller limited to a workspace or tenant gets
  with an empty list: lineage records neither, so the server does not say that the ref exists.
