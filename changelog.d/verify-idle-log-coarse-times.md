---
section: Fixed
---

- **A read-only log check on a kernel with coarse file times no longer misses a write made
  within one clock tick of the previous one.** The check of an idle log now starts only once the
  last change is 20 ms old.
