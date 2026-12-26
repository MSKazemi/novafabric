---
section: Added
---

- **Ask whether a Ray Train run is complete (experimental).**
  `novafabric.evidence.ray_train_workers.aggregate_train_workers` reads the capsules of a run's
  workers and answers `complete` only when each expected worker has exactly one capsule and it
  succeeded. A failed, killed, missing or restarted worker makes the run `partial` when something of
  it is in the set, and so does a capsule whose seal is broken or known to be removed. A failed
  execution that left nothing cannot be seen: the report says its workers are a lower bound
  (`attempts_observed`). Python API only
  ([guide](docs/integrations/ray-train.md)).
