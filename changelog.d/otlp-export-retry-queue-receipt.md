---
section: Added
---

- **Experimental: the OTLP/HTTP trace export can queue, retry and keep a receipt.**
  `novafabric.interop.otlp_delivery` sends what `export_capsule` sends from a bounded in-memory
  queue, retries up to five times, only contacts hosts you list, and writes one JSON receipt per
  delivery outside the capsule. It is opt-in and Python API only. The queue is lost with the
  process, delivery is not exactly-once, and it was tested against a local stub receiver, not a
  running Langfuse ([guide](docs/integrations/langfuse.md)).
