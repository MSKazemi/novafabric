---
section: Changed
---

- **Records and runners that refuse credential-named fields now use the same list of names as the
  URL mask** (works today). Fetch-provenance records, shared-store access and mutation rows, and
  lab and instrument records also refuse new fields named like `passphrase`, `pwd` or
  `access_key`, and a fetch record refuses `sig` and `signature`. Off-host runners no longer forward
  a `NOVAFABRIC_*` variable with such a name unless `extra_env` names it. Ordinary fields such as
  `key`, `status_code` and token counts are accepted as before, and records already stored
  stay readable. `novafabric.retrieval.facet_from_capsule` reads a stored fetch-provenance facet.
