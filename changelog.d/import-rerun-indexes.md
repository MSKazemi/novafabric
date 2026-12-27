---
section: Fixed
---

- **Fixed:** running `nova import` again after it was interrupted now finishes the indexing.
  Capsules that had been stored but not yet indexed were reported as already present and stayed
  out of lineage and the run list.
