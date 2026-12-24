---
section: Added
---

- **Ask whether a Ray Train run is complete (experimental).**
  `novafabric.evidence.ray_train_workers.aggregate_train_workers` reads the capsules of a run's
  workers and answers `complete` only when each expected worker has exactly one capsule and it
  succeeded. A failed, killed, missing or restarted worker makes the run `partial`. Python API only
  ([guide](docs/integrations/ray-train.md)).
