---
section: Fixed
---

- **Limits that were no limit are refused** (works today). Every decimal option of every command refuses `nan` and an
  infinity: `nova audit coverage --threshold nan` could not fail. Whole-number options that took a negative, zero or
  huge value that switched the limit off now have a range, among them `--worm-retention-days`, `--sample`, `--depth`,
  `--top`, `--max-interventions`, `--max-concurrency`, `--observed-epoch` and `--stale-days`.
- **Limit variables no longer switch the limit off** (works today). `NOVA_ALERTS_DEDUP_WINDOW_S` and `TV5_MAX_*_SNAPSHOTS`
  keep the default with a warning, `NOVA_NATS_DUPLICATE_WINDOW_S` is refused, and `nova server` refuses an infinite
  timeout, rate, flush interval or zip ratio.
