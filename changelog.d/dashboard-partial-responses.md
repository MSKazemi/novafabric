---
section: Fixed
---

- **The dashboard no longer presents a partial or failed response as a complete or current one.**
  When the server lists only the newest evidence bundles, the Evidence tab says how many are not
  listed, and Home labels its verified and unverified counts as covering only those. A verify
  request that fails reads `Not verified`, not `invalid`. A failed cost report no longer leaves
  the previous report on screen. Seal verification, secret scan, trust radar and redaction X-ray
  results are hidden once the run field names another run. A run list that fails to load in the
  capsule explorer says so instead of `No other runs available`.
