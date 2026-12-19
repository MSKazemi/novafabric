---
section: Fixed
---

- **The dashboard Registry page no longer reads every listed asset's detail.** It asked for each
  asset on every load and refresh; it now reads only the asset you select. `GET /api/assets`
  carries each asset's `eval_results_total`. While a detail loads, or if it cannot be read,
  the page says so.
