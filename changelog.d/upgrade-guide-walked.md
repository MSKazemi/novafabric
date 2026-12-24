---
section: Fixed
---

- **The upgrade guide was checked by an upgrade of a real v0.122.0 store on SQLite, and corrected.**
  It now says what a v0.122.0 backup leaves out without a word (legal holds, retention policies,
  sessions), that a run killed under v0.122.0 needs `nova doctor --recover --legacy` and stays
  incomplete, and that a new capsule with a secret in a JSON argument is not replayed in mocked mode.
  The "After" list has fourteen more changes that can stop a script, with a check for each, and the
  guide says that `nova server start` of v0.122.0 still starts on a migrated SQLite home.
