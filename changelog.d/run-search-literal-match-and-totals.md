---
section: Fixed
---

- **The run list searches the command as written.** `q` on `/api/runs` and `/api/runs/search`, and
  `agent` on the run-history report, found nothing for a phrase with a space (`python train.py`), a
  quote or a non-ASCII character once the runs index existed, and read `%` and `_` as wildcards.
  All are now literal substrings, ignoring case.
- **`total` no longer shrinks as you page.** With a `cursor`, `total` on `/api/runs` and the
  run-history report, and `total_approx` on `/api/runs/search`, counted only the rows from that page
  on. Every page now reports the whole filtered count.
- **A cut content search says so.** `nova search` prints a line when more runs match than `--limit`,
  and both `nova search --json` and `/api/runs/search?scope=content|all` carry a new `truncated`
  field.
- **`/api/runs` date bounds without a runs index** now treat a date-only `until` as the whole day and
  convert a UTC offset, as the indexed path already did.
