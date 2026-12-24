---
section: Fixed
---

- **`nova verify` and `nova assure` say "not checked" for a misspelt `previous_merkle_dbs` too** (works
  today). With `merkle_db` or `NOVAFABRIC_SEAL_DB_PATH` set, an unknown key that may name another log
  was only warned about, and a capsule whose seal was recorded there read as never sealed. **What may
  change for you:** on such a host `nova assure` exits `1` (`unverifiable`) for every capsule without a
  seal, as exports already refuse them. Correct the key first.
- **Exports from the command line say when a removed seal could not be looked for** (works today): a
  `note:` on stderr when a NovaSeal log is in Postgres or cannot be read. The export itself is unchanged.
