---
section: Fixed
---

- **`nova serve` no longer stalls other requests during four slow ones.** The object store
  statistics and manifest chain, the incident list and the RO-Crate export now work off the event
  loop. RO-Crate exports still run one at a time. The two storage routes look at no more than
  100,000 files each; over that they answer with an `error` message instead of totals or entries.
