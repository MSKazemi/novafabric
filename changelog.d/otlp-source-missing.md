---
section: Changed
---

- **An OTLP trace export that does not say who sent it is no longer recorded as a success
  (experimental).** When a span has no `service.name`, no instrumentation scope name and no NovaFabric
  mark, the run is `partial` with `source_missing` in `metadata.otlp.status_reasons`. The OpenTelemetry SDKs
  name a scope, so exports they write are not affected. **If you write OTLP/JSON by hand**, add a
  `service.name` to the resource. See the [user guide](docs/user-guide.md).
