---
section: Fixed
---

- **`nova backup create` now includes erasure receipts, the erasure queue and import receipts.**
  A restore on a new machine could fail crypto-shred replay for lack of the receipt. `nova restore`
  adds missing records and never overwrites a live one. The set's coverage now also names what it
  does not hold: tokens, some configuration files and pre-unification legal-hold ledgers. Create a
  new backup set to get this coverage. The set file is now created with mode `0600` whatever the
  umask, so a job that reads sets as another user needs access granted to it.
