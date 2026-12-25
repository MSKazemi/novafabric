---
section: Fixed
---

- Commands and server tasks that go through every run now work on one run directory at a time and check
  that it stayed the same. A run whose directory is replaced, removed or made a link while it is read is
  left out of the run and search indexes, the cost ingest and the AI-BOM batch; an audit bundle or EU AI
  Act export fails instead, and can be run again. `nova aibom generate --all` and the cost ingest no
  longer follow a linked entry in the capsule store.
