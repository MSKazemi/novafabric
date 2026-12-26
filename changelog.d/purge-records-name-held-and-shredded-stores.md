---
section: Fixed
---

- When a legal hold is placed between a purge of `nova retention apply` and the clearing of the
  other stores, the record now still names `postgresql-lineage` under `not_erased` if the
  PostgreSQL metadata database holds lineage of the run (experimental). Nothing of a held run is
  removed from those stores.
- A `crypto-shred` of `nova retention apply` that destroys a key now names the configured stores
  that may still hold the data under `not_erased`, as `nova pii erase` does, and the command then
  exits 4 (experimental). Before, its record named none and the command exited 0. This happens once
  for each shred, in the run that destroys the key or in the next one when that run could not record
  it: the capsule stays due, and its later `already_shredded` records name no store.
