---
section: Fixed
---

- **One unreadable record line no longer fails a whole comparison.** In `nova diff` and `GET /api/diff`, a
  line nested too deeply to parse, or holding a number too long to convert, is counted as a skipped line
  (#270).
