---
section: Fixed
---

- **`nova cost estimate` keeps its `not charged` and `charged twice` notes when the price comes from
  the requested model.** A provider can report a dated model id that the catalog only knows by the
  requested alias. Such a call was priced, but its notes were left out. Amounts are unchanged.
