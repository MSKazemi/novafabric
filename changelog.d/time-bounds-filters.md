---
section: Fixed
---

- **Date filters keep the last day and convert offsets.** An upper bound given as a date
  (`--until 2026-07-05`, a report's `to`) now includes that whole day in reports, the run
  list, content search and `nova export-blob`. In reports, the run list and content search a
  bound with a UTC offset is converted instead of being compared as text.
- **A time given as the `until` of `GET /api/analytics/summary` is now an instant.** It used to
  cover that whole day; give a date to include the day.
- **An ISO 42001 audit period with a UTC offset is converted**, not relabelled as UTC.
- **`LocalPIITable` stores and queries event times in UTC.** It dropped the offset before, so
  rows written from an offset-aware local time keep their local wall time and are not rewritten.
