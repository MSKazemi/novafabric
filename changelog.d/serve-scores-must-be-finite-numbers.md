---
section: Fixed
---

- **The release comparison and eval history read only finite numbers as scores.** A value
  that is not a finite number never counts toward a pass:
  `GET /api/reports/release-comparison` reports such a row as `evaluated: false` with its
  `reason`, and `GET /api/assets/{asset_id}/eval-history` and
  `GET /api/reports/eval-regression` answer `score: null`. A NaN or infinity no longer makes
  the eval-regression report fail. JSON shapes are unchanged.
