---
section: Fixed
---

- **One capsule whose `created_at` is a list or a mapping no longer breaks the run lists.** With
  no runs index, the run list, search, `/api/stats` and the run reports answered 500. That run is
  now listed as undated; the runs index still leaves such a capsule out, with a warning.
