---
section: Changed
---

- **The dashboard's run children and run lineage read other runs' lineage a line at a time.** They
  no longer load each `lineage.jsonl` whole. Both answers add `skipped_lines`, and a line that is
  not a JSON object is counted there instead of failing the request. On a shared `nova serve` a line
  over 1,000,000 bytes is left out and counted too, and an answer whose matching lines are over
  8,000,000 bytes is refused with **413**; `nova run lineage` has no such limit. The dashboard says
  how many lines were not shown wherever it lists children or lineage edges.
