---
section: Added
---

- **Ray Train worker capture (experimental).** `novafabric.adapters.ray_train.capture_train_worker`
  writes one capsule per worker execution with its rank and world size, and `record_checkpoint`
  records a checkpoint digest marked `verified` (hashed locally, bounded, no links followed) or
  `self_reported`. Python API only; not yet run on a real Ray installation
  ([guide](docs/integrations/ray-train.md)).
