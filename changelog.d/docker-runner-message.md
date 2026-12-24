---
section: Fixed
---

- **Messages and the dashboard no longer advise commands or files that do not exist.** The Docker
  runner told you to build `.novafabric/runners.yaml`, which nothing reads; it now says to pass
  `--runner-option image=<ref>`. The cost page pointed to `nova cost ingest`, which does not exist;
  it now says to set `NOVA_CLICKHOUSE_URL` and restart `nova serve`. The commands shown on the
  Registry, Policy, Seal, Compliance, Infra, Runs and Admin pages are corrected, for example
  `nova promote direct` and `nova eval agent`. A test now checks every command named in a message
  or in the dashboard source.
