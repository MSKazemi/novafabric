---
section: Added
---

- **Runnable TypeScript agent example, and import limits in the completeness report
  (experimental).** `examples/typescript-ai-sdk/run.py` installs a locked Vercel AI SDK agent with a
  scripted model, sends its telemetry to `nova serve`, and checks the capsules and an Evidence
  Bundle offline; it needs Node 22.6 or later and no API key. For a capsule imported from
  OpenTelemetry, `nova evidence completeness --coverage` now has `not_captured`: calls the agent
  did not export, its process and environment, files and network connections. The signed assertion
  is unchanged. The [guide](docs/integrations/typescript-ai-sdk.md) compares this path with Python
  capture.
