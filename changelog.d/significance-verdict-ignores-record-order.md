---
section: Fixed
---

- **`nova diff --significance`, `nova experiment compare` and the evidence gate no longer depend on
  the order of records or dataset items.** They weighed outcomes only up to the first SPRT
  boundary; they now weigh all of them against the same boundaries, so a verdict and `llr` can
  differ from earlier releases.
