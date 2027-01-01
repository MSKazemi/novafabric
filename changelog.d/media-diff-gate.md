---
section: Changed
---

- `nova diff --media --assert-no-regressions` now gates. It exited 0 whatever the media
  parts showed; it now exits 1 when any part is changed, added, removed or only a
  near-duplicate, and 2 when that cannot be established (malformed model-call lines, or,
  with no difference, a capture that did not finish or lost a model call). Without the
  flag, `--media` still exits 0. A pipeline that passed the flag with `--media` and saw
  success may now fail.
