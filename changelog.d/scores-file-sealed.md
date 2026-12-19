---
section: Fixed
---

- **A score write no longer changes a sealed file in a subdirectory of a capsule.** `nova eval score
  add --scores-file` checked the seal only for a file directly in the capsule. It now refuses (exit 2)
  any path that leads to a file the seal covers, including through a linked directory or `..`, and
  any path into `.seal/`.
