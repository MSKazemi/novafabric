---
section: Security
---

- **`nova lineage root-cause --capsule-dir` reads only run directories directly inside that
  directory.** A run id from imported lineage is now accepted only as a plain name, and a linked
  run directory or `capsule.yaml` is not followed. Such a run is listed in `unchecked_runs`.
