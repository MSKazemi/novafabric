---
section: Fixed
---

- **`nova assure` and the exports no longer read a removed seal as "never sealed" (experimental).**
  Where the NovaSeal log records the run and nothing explains the missing `.seal/`, assure fails
  with integrity `seal_invalid`, an export refuses with reason `seal_removed`, and a regulatory
  report says `seal_status: invalid`, as `nova verify` reports TAMPERED. An export of such a
  capsule worked before without `--require-seal`; there is no flag to restore that. A seal renamed
  away that no unseal record names is treated the same way, with or without a log, as is such a
  capsule given to `nova export-compliance iso42001 --capsule`.
- **The OTLP export, the MLflow link, regression-case promotion, `nova serve` knowledge-graph ingest
  and replay treat a removed seal the same way (experimental).** The export and the link refuse the
  capsule, promotion excludes it as `seal_invalid`, ingest marks it tampered and unverified, and a
  replay that serves recorded responses is refused with reason `seal_removed`. These now check a
  seal against the configured NovaSeal profile, as `nova verify` does.
