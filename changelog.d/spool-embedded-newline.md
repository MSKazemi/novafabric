---
section: Fixed
---

- **The collector spool refuses an event with an embedded newline** instead of storing it and
  delivering it as several broken events (`Spool.Write`, `SpoolWrite` and `NovaPySpool`). One
  trailing newline is accepted. `DLQ.Replay` now returns an error naming any file it could not
  open, after replaying the others, instead of returning `nil`.
