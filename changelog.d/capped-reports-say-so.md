---
section: Fixed
---

- **A run-history report that lists only part of the runs says so** (experimental). The HTML and PDF
  export stopped at the newest 10,000 indexed runs without a word, and now shows a note. The JSON of a
  store without a runs index has `truncated: true` and a note when `limit` left runs out, and `total`
  is then the number of matching runs.
- **The agent filter of the run-history export looks at every indexed run.** It was applied to the
  newest 10,000 only, so an agent whose runs were all older had an empty report.
