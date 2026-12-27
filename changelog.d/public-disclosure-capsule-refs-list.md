---
section: Fixed
---

- **`nova export-public-disclosure` refuses `capsule_refs` that is not a list.** A string such as
  `"sha256:abc"` was recorded as ten references, one per character, and an object as its keys. The
  value must now be a list of strings: the command exits 2, and `POST
  /api/compliance/export/public-disclosure` refuses an object that it used to accept (HTTP 400).
  Check records made earlier from such input.
