---
section: Fixed
---
- `GET /api/aibom/status` no longer counts a sealed capsule without an AI-BOM as
  missing one. The new `capsules_sealed_without_aibom` field holds that count, as
  `nova aibom status` shows it, and the dashboard panel shows it and the invalid
  count.
  `nova aibom status` no longer follows linked capsule directories, as the API never did; it prints
  how many were not counted.
