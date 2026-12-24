---
section: Fixed
---

- **`nova lineage import` files a capsule under its run id.** It used the folder name, so a
  renamed or unpacked capsule became a second run, and importing the original then failed. The
  `run_id` of `capsule.yaml` is now the key, for the command, the dashboard,
  `index_capsule_lineage()` and `nova import`. The folder name is used only when the manifest
  names no run, and a note says so. A copy with fewer edges than the index has for its run is
  skipped with a warning. Provenance graph edges that name no run take the same id.
  **Upgrade:** run `nova lineage import` again on capsules whose folder is not named after the
  run; the rows stored under the folder name are replaced. A script that reads the output sees
  the run id, followed by `from <folder>` when the two differ. In Python,
  `ImportResult.capsule_run_id` is the run id and the new `folder` is the directory name.
