---
section: Fixed
---

- **`nova redact` and `nova serve`'s redact route now also scan `tool-permission-events.jsonl`**
  (works today). They scan a fixed set of record streams and capsule files and everything under
  `inputs/` and `outputs/`, not every file of the capsule.
- **A folder that cannot be read now stops a redaction** instead of being passed over: nothing is
  written, `nova redact` exits `2` and the route answers `409`. At the end of a capture the proof
  names the folder as skipped.
- **A redaction that is refused no longer records redacted files** in its audit entry.
