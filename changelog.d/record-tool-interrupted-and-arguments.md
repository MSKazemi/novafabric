---
section: Fixed
---
- `record.tool` now records a call whose body is cancelled or interrupted. Before, such a call
  left no record, although its effect may have happened.
  The record of an interrupted call has no answer to serve: mocked replay leaves it out when a
  later record of the same call can be served, so a run with a timeout and a retry still replays.
  An interrupted call that was not made again is refused, as before.
- `record.tool` records the arguments as they were when the call was made. Before, a body that
  changed a list or dict argument changed what the record (and its argument digest) showed.
