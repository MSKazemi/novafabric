---
section: Fixed
---

- **The release comparison and eval history read only finite numbers as scores.** A value
  that is not a finite number never counts toward a pass:
  `GET /api/reports/release-comparison` reports such a row as `evaluated: false` with its
  `reason`, and `GET /api/assets/{asset_id}/eval-history` answers `score: null`. JSON shapes
  are unchanged.
