---
section: Security
---

- **`nova audit` no longer counts files a capsule's seal does not cover as evidence.** A stream or
  `redaction_manifest.json` added after sealing satisfied controls, so coverage could rise without
  anything from the run. Behaviour change: `nova audit map`, `coverage` and `report` (CLI and HTTP)
  can report lower coverage for sealed capsules holding added or edited files; unsealed capsules
  and seals made before per-file digests are counted as before. Re-run audits of sealed capsules
  that may have gained files.
