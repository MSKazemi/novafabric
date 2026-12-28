---
section: Fixed
---

- **Four public-sector exports refuse a list field that is not a list.** A string such as
  `"sha256:abc"` was recorded as ten entries, one per character, and an object as its keys. This
  applies to `capsule_refs` of `nova export-public-disclosure` and `nova export-election-disclosure`,
  `record_index` of `nova export-foia` and `factors` of `nova export-citizen-explanation`. Each must
  now be a list of non-empty strings, so a blank entry is refused too: the command exits 2, and the
  matching `POST /api/compliance/export/...` route refuses the request (HTTP 400 for an object it used
  to accept). `redactions` of `nova export-foia` must be a list too: `""` and `{}` used to read as
  none. Check records made earlier from such input.
