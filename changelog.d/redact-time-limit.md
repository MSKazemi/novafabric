---
section: Changed
---

- **`nova redact` and `nova serve`'s redact route now stop after 600 seconds** (works today) instead
  of running as long as the run is large. At the limit nothing is rewritten, removed or unsealed:
  the command exits `2` (the route answers `413`), so treat the run as not redacted. For a very
  large run, pass `--time-limit SECONDS` or set `NOVAFABRIC_REDACT_TIME_LIMIT` (up to `86400`).
  The scan at the end of a capture has no limit.
- **A redaction scans all it reads before it writes anything.** Nothing is written when the scan
  fails, or when a file it reads or the earlier redaction proof was changed, added or removed
  meanwhile. The writes that follow are made
  file by file: a full disk, a folder that cannot be written or Ctrl-C while they run can still
  leave the capsule partly redacted with no new proof, and the command says so. Treat such a
  capsule as not redacted and run it again.
