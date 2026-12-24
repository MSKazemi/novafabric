---
section: Fixed
---

- **Parallel `nova session add` commands on one session no longer lose members.** Each add replaced the
  whole manifest, so a member added at the same time by another process was dropped while both commands
  reported success.
- **A comma inside a quoted `IN` value stays part of the value** (`asset IN ('a,b', c)`). It was split
  into two values that matched nothing.
- **Indexing or deleting one run from two processes at once no longer corrupts the content search
  index.** An index already reporting `database disk image is malformed` is not repaired by this.
