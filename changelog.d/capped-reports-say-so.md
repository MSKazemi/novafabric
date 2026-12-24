---
section: Fixed
---

- **A dashboard report that lists only part of its rows says so** (experimental). The alert digest
  (newest 1,000 entries of each log), the dashboard audit (newest 5,000 entries) and the run-history
  export (newest 10,000 runs) stopped at their limit without a word. The JSON now has
  `truncated: true` and the reason in `notes`, the CSV answer has the file name `…-partial.csv` and
  the headers `X-Nova-Report-Truncated` and `X-Nova-Report-Rows`, and the HTML and PDF show the note.
  So does the run-history JSON of a store without a runs index when `limit` left runs out.
- **The agent filter of the run-history export looks at every indexed run.** It was applied to the
  newest 10,000 only, so an agent whose runs were all older had an empty report.
