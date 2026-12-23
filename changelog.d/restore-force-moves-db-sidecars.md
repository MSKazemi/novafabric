---
section: Fixed
---

- **`nova restore --force` no longer replays a newer write-ahead log into the restored database.**
  `-wal`, `-shm` and `-journal` files stayed in the home when their database was moved aside, so
  SQLite applied them to the restored copy and the moved-aside copy lost those rows, while the
  restore reported success. They now move aside with their database.
