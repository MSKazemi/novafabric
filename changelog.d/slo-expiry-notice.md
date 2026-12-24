---
section: Added
---

- **CI warns before a measured performance number expires.** From 30 days before the `revalidate_by`
  date of a measured entry in `tests/bench/slo_catalog.toml`, the `lint` job shows a warning and a
  table in its job summary. The catalog test still fails once the date has passed.
