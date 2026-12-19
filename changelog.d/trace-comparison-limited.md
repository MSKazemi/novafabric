---
section: Fixed
---

- **A trace comparison that finds nothing now says it was limited.** The Diff tab's trace comparison
  reads span names, nesting and duration, and says so when nothing differs. It also counts
  `trace.jsonl` lines that could not be read. The aligned diff's "No differences" now says that
  trace spans are not part of that comparison.
