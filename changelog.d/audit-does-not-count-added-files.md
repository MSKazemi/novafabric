---
section: Security
---

- **`nova audit` no longer counts files a capsule's seal does not cover as evidence.** A stream or
  `redaction_manifest.json` added after sealing satisfied controls, so coverage could rise without
  anything from the run. Behaviour change: `nova audit map`, `coverage` and `report` (CLI and HTTP)
  can report lower coverage for sealed capsules, and a capsule with an older seal that passed
  `nova audit coverage` before can now FAIL its threshold: added or edited files are not counted, and a seal
  made before per-file digests leaves its capsule's streams unverifiable, so they are not counted
  either. Never-sealed capsules are counted as before where sealing is not set up. Re-run audits of
  sealed capsules.
