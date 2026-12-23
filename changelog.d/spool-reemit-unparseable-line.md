---
section: Fixed
---

- **`nova capture --emit-spool` (experimental) no longer fails on an unparseable tool-call line.**
  A deeply nested line or an over-long integer in `tool-calls.jsonl` is skipped like other
  malformed lines, instead of raising out of capture.
