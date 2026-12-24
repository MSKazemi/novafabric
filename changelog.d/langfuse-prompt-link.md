---
section: Added
---

- **An imported run says which Langfuse prompt its model calls used** (experimental). When a model
  span sent to the OTLP import carries Langfuse's prompt name and version, the capsule keeps them on
  the call and the dashboard shows them as "stated by the source, not checked". NovaFabric does not
  call Langfuse, and does not record the prompt as an asset.
- **The OTLP import reads the Langfuse SDK's own spans** (experimental). Its generations, embeddings
  and tools carry only `langfuse.*` attributes and were skipped. They now become model and tool
  calls, with content withheld as usual, and a span at Langfuse's level `ERROR` counts as failed.
  Tested with the Python SDK 5.3.0 and a self-hosted Langfuse 4.104.0.
  See [the guide](docs/integrations/langfuse.md#which-langfuse-prompt-a-run-used).
