---
section: Changed
---

- **`nova ledger anchor` warns on a sealed capsule.** It still anchors, and now says on stderr that
  `.ledger/` is not covered by the seal, so `nova verify --strict` reports it.
