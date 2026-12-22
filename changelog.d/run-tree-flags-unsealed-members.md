---
section: Changed
---

- **The run tree says which members' parent and role a seal vouches for.** `GET /api/runs/{run_id}/tree`
  adds `membership_verified` to every node (`true`, `false` when the capsule is sealed and the seal does
  not cover `capsule.json`, `null` when it is not sealed; an additive field). `nova run show` marks an
  unsealed capsule `(unsealed)` when other capsules in the tree are sealed, beside the `(unverified)` mark
  for a sealed one the seal does not cover.
