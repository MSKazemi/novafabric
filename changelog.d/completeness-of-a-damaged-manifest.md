---
section: Fixed
---

- Evidence completeness no longer stops with a traceback on a `capsule.yaml` whose `capture` block is empty or is
  not a mapping. A drop count in it that is not a whole number is now refused by name, never read as no drop. The
  coverage report (`nova evidence completeness --coverage`) now says when `capsule.yaml` is absent or cannot be
  read as a mapping, instead of listing nothing as not captured.
