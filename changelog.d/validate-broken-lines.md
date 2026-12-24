---
section: Fixed
---

- **A run with record lines that are not valid JSON objects is no longer called complete** (works
  today). `nova validate` still exits 0 for such a line in a stream whose readers skip it, but its
  warning gives the file and the line numbers. `nova evidence completeness` counts such lines in the
  new optional field `unreadable_counts`, a safety case that rests on such a run is contested, the
  compliance reports say `partial`, and the dashboard's *Capture completeness* check no longer reads
  *Passed*. The Annex IV export refuses a record stream it cannot read.
