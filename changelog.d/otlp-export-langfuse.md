---
section: Added
---

- **Experimental: export a capsule's call metadata over OTLP/HTTP, for example to Langfuse.**
  `novafabric.interop.otlp_export.export_capsule` sends one trace request to the endpoint you name,
  with your headers, only when you call it. Prompts, responses, tool arguments and results are never
  sent. Python API only; tested against a local fake receiver, not against a running Langfuse
  ([guide](docs/integrations/langfuse.md)).
