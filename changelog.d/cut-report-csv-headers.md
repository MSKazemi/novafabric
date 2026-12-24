---
section: Added
---

- **A cut report CSV says how many rows it holds** (experimental). When a dashboard report lists only
  part of its rows, the CSV answer now has the headers `X-Nova-Report-Truncated: true` and
  `X-Nova-Report-Rows`, next to the file name `…-partial.csv`. The file itself is unchanged.
