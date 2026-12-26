---
section: Security
---

- **`nova restore` replays a shred that only the key store's note holds** (experimental). A sweep that was
  cut off after destroying a key left a note in `dek.db` and no audit record, and a restore of a set from
  before the shred brought the key back and exited 0. The restore now reads the notes of the home being
  restored, of the stores it moved aside there and of the home `NOVAFABRIC_HOME` names, destroys that key
  again, and keeps the note for the next sweep. The same note answers a record whose receipt could not be
  written. **The restore now fails when one of those `dek.db` files cannot be read** (no permission, locked,
  corrupt, empty, not a file, behind a link that does not resolve, or in a directory that cannot be searched or
  listed) or holds a note that cannot be read, and the restored home holds a key; the refusal says what to do.
  It does not fail when the restored home holds no key. It also fails when an audit log or the erasure queue
  cannot be read, and an error during the replay is now a failed step: before, a home that could not be searched
  ended the command with exit 2 and advice to name another home, which then passed with the key back.
  A lost `dek.db` loses the note, and an unmounted volume that leaves an empty directory is not noticed
  ([guide](docs/ops/backup-restore.md#a-shred-that-is-not-on-record-yet)).
