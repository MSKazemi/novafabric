---
section: Fixed
---

- **`nova seal log verify` now checks every stored tree head of a Merkle log (SQLite and
  Postgres), not only the newest** (works today). A log whose earlier entries had been rewritten
  together with the newest head was reported consistent; it now fails, as does a log with earlier
  heads removed. An untouched log is unaffected, with one exception: a Postgres log appended to
  concurrently by v0.107.0 or earlier, whose appends took no lock, can now fail although nothing
  was altered. The check costs more: O(N log N) hashes, about 10 per entry at a million entries (19 for
  a log created by v0.105.0 or earlier) instead of one:
  6.2 s in all on our test machine (9.6 s for the older log). Run it as a scheduled audit on a log of that size.
- **`nova merkle-tree` refuses a `sealed_root` given with no leaf hashes** (exit 2) instead of
  reporting that the root matches.
