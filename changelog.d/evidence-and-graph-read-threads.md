---
section: Fixed
---

- **Many evidence or knowledge-graph reads no longer hold up the rest of `nova serve`**
  *(experimental)*. Both ran in the pool that other routes share. Each now has its own, and at most
  four Evidence Bundle reads run at once.
