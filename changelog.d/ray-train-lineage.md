---
section: Added
---

- **Ray Train capsules can link datasets, models and restarts (experimental).**
  `record_dataset`, `record_model` and `record_restored_checkpoint` keep a reference and a digest,
  never the content. `aggregate_train_workers` reports `references`, `reference_conflicts`,
  `restored_from` and `unlinked_restores`
  ([guide](docs/integrations/ray-train.md)).
