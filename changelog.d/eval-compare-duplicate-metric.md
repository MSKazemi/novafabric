---
section: Fixed
---

- **`nova eval compare` refuses a metric that one run lists twice with different values.** The
  last value was used without a word, so a run listing `accuracy` as 0.1 and then 0.9 passed
  against a baseline of 0.9. Such files now cannot be compared (exit `2`).
