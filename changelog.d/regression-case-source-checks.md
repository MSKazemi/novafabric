---
section: Changed
---

- **Experimental: `promote_failure` checks a reviewed regression case against its capsule and its
  source run.** An input that is unchanged text from the capsule is excluded
  (`unchanged_captured_text`) unless the reviewer sets `captured_text_approved=True`, which is
  recorded with the item. Captured text that cannot be compared in full, for example JSON nested more
  than 4 levels deep inside JSON text, excludes the case (`capture_not_checked`).
  Two cases of one run, capsule or trace can no longer sit on both sides of a holdout under different `group` names. An e-mail address in `group`, `trace_id`, `rubric` or
  `data_license` is refused as well. The limits are in
  [Failing runs to regression datasets](docs/integrations/regression-datasets.md).
