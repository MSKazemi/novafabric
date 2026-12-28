---
section: Fixed
---

- **`nova lineage` text output keeps each id on one line.** A newline or other non-printable
  character in an id or error text from imported lineage could start a line that looked like part of
  the report. `provenance`, `blast-radius`, `replay-chain`, `time-travel` and `root-cause` now show
  such characters as escapes. JSON output is unchanged.
