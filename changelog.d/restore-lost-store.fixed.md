---
section: Fixed
---

- **`nova restore` of a manifest-only set reports an object store that fails part-way** (works today). Once the first
  check had passed, a lost connection or a commit that could not be parsed ended the command in a traceback, and the
  replay of recorded crypto shreds did not run. The steps that need the store now fail with a reason, the other steps
  run, and the command exits 1.
