---
section: Fixed
---

- `nova dsar assemble` refuses `gaps` or `records` of the wrong shape. A text in `gaps` was listed as one gap per
  character, and an object in place of the `records` list could give a package with no capsule and no error.
