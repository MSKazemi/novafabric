---
section: Fixed
---

- **Ray capture (experimental): a partly copied capsule no longer makes a report `complete`.**
  `aggregate_ray_attempts` and `aggregate_train_workers` compare each capsule with the files its
  manifest lists and reject one that lacks a file, holds other bytes or was cut short as
  `damaged_copy`. Identifiers that are not of the expected form, and a capsule that names itself as
  its parent, are rejected as `not_a_ray_attempt`.
- **Ray tasks check the `nova_context` they receive** (experimental). A malformed one was recorded as
  it was, and its parent was looked up as a path; it is now ignored with a warning and the task still
  runs. See [the guide](docs/integrations/ray-core.md#what-can-be-claimed-falsely).
