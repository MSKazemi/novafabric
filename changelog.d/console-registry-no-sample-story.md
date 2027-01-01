---
section: Fixed
---

- **Console: the registry no longer invents an eval failure** for an asset named
  `code-review-prompt@0.2.0`. It took such an asset for the public demo's sample: it opened it first
  and said that its "edge-case-coverage" suite had failed with score 0.62. The public demo's records
  and sample files are also no longer part of the console's download.
