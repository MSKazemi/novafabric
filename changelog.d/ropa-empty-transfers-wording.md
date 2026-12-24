---
section: Changed
---

- **The CLI reference now says what an empty `third_country_transfers` list in a RoPA export
  means.** `nova export-ropa` and `POST /api/compliance/export/ropa` take no transfer details, so
  the list is always empty. It is not a statement that no transfer took place.
