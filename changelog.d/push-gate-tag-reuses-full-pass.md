---
section: Changed
---

- **A tag from the superset git reuses the full pass too.** When the published files of a tagged commit
  match a tree with a recorded full pass, the gate for that tag runs nothing: the full suite tests only
  the published files. Without a recorded pass, the tag still runs the full suite.
