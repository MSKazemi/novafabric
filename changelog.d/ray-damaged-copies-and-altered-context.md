---
section: Fixed
---

- **Ray tasks check the `nova_context` they receive** (experimental). A malformed one was recorded
  as it was, and its parent was looked up as a path; it is now ignored with a warning and the task
  still runs. See [the guide](docs/integrations/ray-core.md#what-can-be-claimed-falsely).
