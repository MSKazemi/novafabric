---
section: Fixed
---

- **Console: bulk "Promote" no longer archives production assets.** A production asset in the
  selection was moved to `archived`, a final state, with no confirmation. Production and archived
  assets are now left as they were, and the message says how many. The status filter of the Registry
  tab also offers `validated` and `pending_approval`.
- **Console: an archived asset is no longer offered for promotion.** The server refuses to promote
  an archived version; only a rollback can restore one.
