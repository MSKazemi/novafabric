---
section: Changed
---

- **`nova diff` compares the asset versions two runs recorded** (experimental). An asset in
  `assets.jsonl` that was added, removed or recorded at another version or content hash is listed
  and counted as a change, so `--assert-no-regressions` now exits `1` where it used to pass. A moved
  label with the same version is not a change; an unresolved version is reported as not comparable
  and makes the gate exit `2` when nothing else differs. Records show what a run declared, not that
  a file was read.
