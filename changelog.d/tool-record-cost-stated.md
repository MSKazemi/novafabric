---
section: Changed
---

- The documentation now states what a tool record costs at the default capture level: a result
  over 64 KiB is not scanned and keeps no digest, argument size has no such bound, and the rate
  depends on the shape of the value. The figure given before (150 µs per KiB) was too low.
