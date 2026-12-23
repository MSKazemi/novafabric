---
section: Added
---

- **TypeScript agents, one client qualified (experimental).** The new
  [Vercel AI SDK guide](docs/integrations/typescript-ai-sdk.md) shows how AI SDK 7.1.18 telemetry
  reaches a Run Capsule through OTLP ingest, and what is left out: the partial text of a broken
  stream is not exported, and with `LegacyOpenTelemetry` the tool call is missing while the run
  still says `success`. It is an import of the agent's telemetry, not native capture or replay.
  A committed fixture checks it offline; no Node is needed to run the tests.
