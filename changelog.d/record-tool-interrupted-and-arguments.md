---
section: Fixed
---
- `record.tool` now records a call whose body is cancelled or interrupted. Before, such a call
  left no record, although its effect may have happened. The record of an interrupted call cannot be served, so a strict mocked replay of a `forensic` run in which a tool timed out and was retried can be refused.
- `record.tool` records the arguments as they were when the call was made. Before, a body that
  changed a list or dict argument changed what the record (and its argument digest) showed.
