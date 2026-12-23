---
section: Fixed
---

- **PROV-N export no longer writes capsule text as PROV-N statements.** A `created_at` or
  `finished_at` that only began with a date-time was written bare with the rest of the value,
  and a command with line breaks produced an invalid string literal. Such a time is now left
  out and line breaks are escaped.
- **A DSAR package keeps every data category of a capsule listed twice.** Only the first
  record was kept. Records for one capsule are now combined, and records that disagree on
  another field are refused.
- **A system card is refused when a `model-calls.jsonl` line cannot be read.** The line was
  skipped, so a signed card could leave out a model the run called.
