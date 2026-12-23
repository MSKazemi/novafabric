---
section: Fixed
---

- **A shared server holds the routes that load a run's lineage whole to its read limits.**
  `POST /api/kg/detect`, `/api/kg/attack-path`, `/api/kg/blast-radius` and
  `GET /api/lineage/{run_id}/emit-openlineage` now answer 413 for a `lineage.jsonl` over the
  `--max-diff-*` limits, and build nothing from part of it. `emit-openlineage` also holds
  `capsule.yaml` to `--max-diff-manifest-bytes`. A local server has only the limits you set.
