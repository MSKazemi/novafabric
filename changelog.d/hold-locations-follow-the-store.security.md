---
section: Security
---

- **`nova serve` applies what lies beside a linked capsule store to a delete.** When the store is a
  link, the dashboard delete now honours the legal holds, WORM locks and retention policies beside
  the link and beside its target. Before, it looked beside the target only, so `GET /api/holds`
  could list a hold that the delete did not apply. Evidence cart exports record these holds too.
- **Storage that goes away no longer hides a hold.** `nova serve`, `nova retention apply`, `nova pii
  erase` and bulk delete look for holds again before every deletion and key erasure, and remember
  what they have seen. A location that was there and is gone refuses the deletion as an active hold
  `__corrupt__:<registry>`, and `GET /api/holds` lists it that way. If you moved or removed such a
  location on purpose, restart `nova serve`.
