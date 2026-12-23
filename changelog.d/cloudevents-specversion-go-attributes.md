---
section: Fixed
---

- **CloudEvents readers accept version 1.0 only, and the Go mapper keeps the producer's context
  attributes** (experimental). Python `from_cloudevents()` and Go `FromCloudEvent` now refuse a
  `specversion` such as `0.3`. The Go mapper no longer drops `subject`, `dataschema` or a
  non-default `datacontenttype` on a round-trip; they are kept in the envelope's optional
  `cloudevents_extensions` field.
