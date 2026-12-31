---
section: Fixed
---
- `record.tool` now records a call whose body is cancelled or interrupted. Before, such a call
  left no record, although its effect may have happened.
- `record.tool` records the arguments as they were when the call was made. Before, a body that
  changed a list or dict argument changed what the record (and its argument digest) showed.
