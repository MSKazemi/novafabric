---
section: Changed
---

- **The run lists no longer call a capsule sealed when its seal does not verify.**
  `GET /api/runs`, `/api/runs/search` and `/api/filter/runs` leave `sealed` out for it and add
  `seal_invalid: true`; the dashboard badges the run and keeps redaction off. Each sealed run
  on a page is verified, and the result is reused while the files it depends on are unchanged.
