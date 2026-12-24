---
section: Fixed
---

- **A `nova capsule delete` refusal at the retention check prints "Deletion blocked:" once, and a
  retention-window refusal says which age was used:** the smaller of `--age-days` (not given = 0) and the manifest
  age. An unrecognised `NOVA_CAPTURE_LEVEL` message gains a missing space.
