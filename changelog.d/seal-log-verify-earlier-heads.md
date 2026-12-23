---
section: Fixed
---

- **`nova seal log verify` now checks every stored tree head of a SQLite Merkle log, not only the
  newest** (works today). A log whose earlier entries had been rewritten together with the newest
  head was reported consistent; it now fails, as does a log with earlier heads removed. An
  untouched log is unaffected. The Postgres backend still compares only the newest head.
- **`nova merkle-tree` refuses a `sealed_root` given with no leaf hashes** (exit 2) instead of
  reporting that the root matches.
