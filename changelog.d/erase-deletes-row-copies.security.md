---
section: Security
---

- **An erasure deletes the key-row copies that `nova pii dek-rows` made of the subject's key** (experimental). `repair` and
  `remove` copy a row, with its key, to `dek-row-backups/`; an erasure did not look there, so the receipt said the key was
  destroyed while a copy still held it. The copies that name the subject or hold the same key are now deleted, also when the
  row itself was removed; the replay of an erasure by `nova restore` deletes only those that hold the key it destroys again.
  A copy that is the only one of its key goes after the erasure is on record. A held or deferred erasure deletes nothing. A sweep records
  `skipped` (`row_copies_unchecked`) rather than `no_dek` when such a file may hold the key. A file there that cannot be read, shows no subject or
  cannot be deleted is counted in the optional field `key_copies_may_remain`, and the command, the REST routes and the
  dashboard say so. A copy left by an earlier erasure is deleted when that subject is erased again.
  See [`nova pii dek-rows`](docs/cli-reference.md#nova-pii-dek-rows).
