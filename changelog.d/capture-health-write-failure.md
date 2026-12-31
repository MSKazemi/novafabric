---
section: Fixed
---

- **A `capture-health.json` that cannot be written is now logged.** It failed silently, and a capsule
  without the report reads as one that lost nothing. The warning names the run, the kind of error
  and the drop counts. The capsule itself is still not marked.
