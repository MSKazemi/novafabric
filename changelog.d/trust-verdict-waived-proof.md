---
section: Changed
---

- **A waived redaction proof is a skipped check, and exports say what a seal did not cover** (works
  today). With `--allow-unsafe-skips`, an export of a capsule whose seal does not cover
  `redaction-proof.json` records LLM02 as `skipped (unsafe)`: the Evidence Bundle carries no
  redaction attestation for that run, and the export policy sees one more unsafe skip. A capsule
  sealed before per-file digests still exports, and the bundle or export manifest records `seal
  predates per-file digests; files not individually covered`. `nova verify` and the dashboard print
  these notes; the verify API adds `seal_notes`. `nova assure` names the redaction proof when it
  skips LLM02 for this reason.
