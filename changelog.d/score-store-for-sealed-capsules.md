---
section: Changed
---

- **A score written after a capsule was sealed no longer changes the capsule** (experimental).
  It goes to `$NOVAFABRIC_HOME/scores/`, keyed by the run and its seal, so
  `nova verify --strict` still passes after `nova experiment run` and every other score writer.
  Score readers see both places; deleting or purging a capsule removes its stored scores, and
  `nova backup` carries them. Writes that were refused because the seal covered `scores.jsonl`
  now succeed. Stored scores are not signed, are not part of exported bundles, and do not travel
  with a copied or uploaded capsule.
