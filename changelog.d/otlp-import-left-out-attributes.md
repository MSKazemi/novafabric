---
section: Added
---

- **An OTLP trace import says which span attributes it left out (experimental).** The capsule
  (`metadata.otlp.attributes_dropped`, `dropped_attribute_keys`) and the response of
  `POST /api/otlp/v1/traces` count them and name their keys, searched for secrets and bounded. See the
  [user guide](docs/user-guide.md).
