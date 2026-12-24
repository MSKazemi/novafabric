---
section: Added
---

- **A capture killed right after it started says which call it was** *(experimental)*. The framework
  adapters write the framework and, for Ray, `logical_id` and `parent_run_id` into the lock file
  beside the capsule. `aggregate_ray_attempts`, `nova doctor --recover` and the incomplete-capsule
  message name them; without a record the call is `not known`, never guessed. Older versions ignore
  the new line ([details](docs/architecture/run-capsule.md)).
