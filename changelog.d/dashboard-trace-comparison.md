---
section: Fixed
---

- **The Diff tab's trace comparison no longer says two traces are "structurally identical" when the
  runs differ.** It now states what it compared (span names, nesting and duration) and points to the
  comparison above when that found differences. A repeated span that only one run has, and a span
  whose parent is not in the trace, are no longer left out; spans that cannot be placed in the tree
  are counted.
