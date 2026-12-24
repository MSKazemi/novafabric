---
section: Added
---

- **An imported run says which Langfuse prompt its model calls used** (experimental). When a model
  span sent to the OTLP import carries Langfuse's prompt name and version, the capsule keeps them on
  the call and the dashboard shows them as "stated by the source, not checked". NovaFabric does not
  call Langfuse, and does not record the prompt as an asset. Not tried with an export from a running
  Langfuse. See [the guide](docs/integrations/langfuse.md#which-langfuse-prompt-a-run-used).
