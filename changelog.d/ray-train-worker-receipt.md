---
section: Added
---

- **Ray Train worker capture (experimental).** `novafabric.adapters.ray_train.capture_train_worker`
  writes one capsule per worker execution with its rank and world size, and `record_checkpoint`
  records a checkpoint digest marked `verified` (hashed locally, bounded, no links followed) or
  `self_reported`. `NOVAFABRIC_CAPTURE_STRICT=1` is honoured. Python API only; run on Ray 2.61.0 on one machine
  ([guide](docs/integrations/ray-train.md)).
