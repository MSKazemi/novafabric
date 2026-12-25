---
section: Fixed
---

- **An OTLP trace import no longer reads as a success in three damaged exports (experimental).** The run is
  `partial` when a span's `attributes` cannot all be read (`span_attributes_invalid`), when the call id a model
  asked for is only on a span of a tool with another name (`tool_outcome_missing`), and when two resources or
  scopes send spans with the same ids and content, which are now both kept (`duplicate_span_id`). See the
  [user guide](docs/user-guide.md).
- **An imported capsule says how many span events and span links it does not hold**, in
  `metadata.otlp.span_events_not_kept` and `metadata.otlp.span_links_not_kept`.
