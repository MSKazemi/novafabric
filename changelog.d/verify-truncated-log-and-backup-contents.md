---
section: Fixed
---

- **`nova seal log verify` fails when leaves are missing from the end of the log.** It compared only
  the tree head at the remaining size, so a log with its newest entries removed, or all of them,
  was reported consistent. A stored head that covers more leaves than the log holds is now an error,
  on SQLite and Postgres. A log whose heads were removed too is still only detectable against a root
  you kept outside it (`--consistency N --old-root ROOT`).
- **`nova backup verify` and `nova restore` check that the archive holds what its manifest lists.** A
  set listing no members, or holding an entry the manifest does not list (an added file, or a second
  entry under a listed name), used to verify. Both now fail. If you unpacked a set and packed it
  again, make sure no extra files went in.
