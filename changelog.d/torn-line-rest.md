---
section: Fixed
---

- **Replay event writers and the storage migration log no longer join a new record to a partial line.** A line of the
  replay event log that does not parse is now itself reported (`event_log_incomplete`), not skipped.
- **One bad energy receipt line no longer stops an evidence export.** The bundle carries the file as it is, the signed
  run statement records how many lines are not a readable receipt, and export and verify print that note.
- **The lineage JSONL to Parquet conversion (library API) leaves out a bad line, logs it and can return its line
  number** instead of raising.
