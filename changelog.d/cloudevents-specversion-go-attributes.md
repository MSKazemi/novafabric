---
section: Fixed
---

- **CloudEvents readers accept version 1.0 only, and the Go mapper keeps the producer's context
  attributes** (experimental). Python `from_cloudevents()` and Go `FromCloudEvent` now refuse a
  `specversion` such as `0.3`, and Python also refuses an event without one. The Go mapper no longer drops `subject`, `dataschema` or a
  non-default `datacontenttype` on a round-trip; they are kept in the envelope's optional
  `cloudevents_extensions` field.
- **Python reads the payload of a Go-produced CloudEvent** (experimental). `from_cloudevents()`
  ignored `data_base64`, so the payload was lost. It is now decoded (at most 4 MiB of base64,
  JSON object only); an event with both `data` and `data_base64` is refused.
