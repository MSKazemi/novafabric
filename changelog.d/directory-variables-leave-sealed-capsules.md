---
section: Security
---

- **Directories named by an environment variable add nothing to a sealed capsule.** When
  `NOVAFABRIC_HOME`, `NOVAFABRIC_SESSION_DIR`, `NOVAFABRIC_EVIDENCE_DIR`,
  `NOVAFABRIC_KEYRING_DIR`, `NOVAFABRIC_RATCHET_DIR` or `TV5_SNAPSHOT_DIR` points into one,
  the sessions, keys, tokens, holds, dashboards and bundles that would be written there are
  refused: a command exits 2 and the HTTP API answers 409. `NOVAFABRIC_SPOOL_DIR` and
  `NOVAFABRIC_OTLP_LOG_DIR` are skipped with a warning, so the workload goes on. A new run
  capsule under a sealed directory is still written, with a warning. The event rebuild and
  orphan-placeholder library writers refuse the same way.
