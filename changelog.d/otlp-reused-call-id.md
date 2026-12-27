---
section: Fixed
---

- **An OTLP import no longer reads as `success` when a later model turn reuses a tool call id and only the
  earlier call ran.** A tool span that ended before the requesting model span began is not the outcome of
  that request, so the run is `partial` with `tool_outcome_missing`. The check compares the two spans' own
  times: clocks that disagree between services can give the same result.
