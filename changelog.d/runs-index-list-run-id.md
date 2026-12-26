---
section: Fixed
---

- **A capsule whose `run_id` is a list or a mapping is listed as `unreadable`.** The runs index
  listed the printed form of the value, such as `['a', 'b']`, as the run's id. The run is now
  listed under the name of its directory, and the server log names the field. A row written the
  old way is replaced at the next reindex.
