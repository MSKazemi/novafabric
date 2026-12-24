---
section: Fixed
---

- **`nova drift fingerprint` (experimental) no longer reports "stable" when the baseline called tools
  and the run shows no tool calls.** With the new optional `calls_captured: true` the run is reported
  as shifted. Without it, or when the run lacks the baseline's scores, the result is unknown unless
  what could be compared already shifted.
