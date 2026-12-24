---
section: Fixed
---

- **An imported capsule that is exported again now says it was imported.** The OTLP export and
  `novafabric.otel.emit_spans` put `novafabric.capture_mode` (`otel-import`, or `manual`) on every
  span of a capsule that NovaFabric did not capture itself. Before, such spans looked like its own
  capture. Spans of captured capsules are unchanged
  ([guide](docs/integrations/langfuse.md)).
