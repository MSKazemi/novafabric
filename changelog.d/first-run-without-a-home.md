---
section: Fixed
---

- **`nova db upgrade --track registry` works before `NOVAFABRIC_HOME` exists.** It failed with
  `alembic upgrade failed (OperationalError)`; it now creates the folder, as the other stores do.
  With a home that cannot be written, both SQLite tracks print one line that names the path and
  exit `2`; the metadata track printed a traceback and exited `1`.
- **A read no longer creates `NOVAFABRIC_HOME`.** `nova list`, `report`, `inspect`, `insights`,
  `search`, and the reading commands of `prompt`, `label`, `lineage`, `incident`, `dashboard`,
  `annotate queue`, `eval score config` and `server` created the home and an empty database only
  to say that nothing is there. They now answer as for an empty home, also when they may not
  write to it.
- **A database that cannot be opened or written is one `error:` line and exit `2`.** 46 commands
  ended in an `sqlite3.OperationalError` traceback when the home was read-only.
- **`nova server revoke-token` says that the token was not found when none was ever issued.** It
  answered `unable to open database file`.
- **Four sample outputs in the CLI reference match what the commands print:** `nova replay`,
  `nova verify`, the JSON of `nova diff` on two asset versions (`has_changes`), and the files of
  an Evidence Bundle (`attestations/bundle.intoto.json`).
