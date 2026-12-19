---
section: Fixed
---

- **Python writers that name their own files stay out of a sealed capsule.** Writers given a
  directory inside one (BagIt, Annex IV and science crate exporters, experiment, view, promotion,
  local export and key stores, among others) raise `SealedCapsuleError` and write nothing. Writers
  given one file refuse a sealed file the same way.
