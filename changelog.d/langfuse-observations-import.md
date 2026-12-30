---
section: Added
---

- **A Langfuse trace can be imported as a Run Capsule (experimental, Python API only).**
  `novafabric.interop.langfuse_import` reads one trace through the observations API with `GET`
  requests only, keeps call metadata and no content, and passes it to the OTLP importer. You must
  name the hosts that may receive the keys (`allowed_hosts`); link-local and cloud metadata
  addresses are always refused, private network addresses unless you opt in. A read stopped by a
  page, size or time limit, or by a repeated cursor, makes the capsule `partial` and says why.
  Tested against offline fixtures and a self-hosted Langfuse 4.104.0, not against Langfuse Cloud
  ([guide](docs/integrations/langfuse-import.md)).
