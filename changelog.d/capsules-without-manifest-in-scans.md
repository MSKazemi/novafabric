---
section: Fixed
---

- **`aibom generate --all`, `aibom status`, `annotate queue populate` and a parent-folder
  `lineage emit-openlineage` say why they leave a folder out.** A folder that holds capsule records
  or `.seal/` and no `capsule.yaml`, or that cannot be read, is named with that reason:
  `generate --all` counts it as failed, `populate` and `emit-openlineage` handle the other capsules,
  all three exit 1, and `status` no longer reports `complete`. A capture that still runs is named and
  changes no exit code (not on Windows, which has no run lock). The `populate` summary lists the names
  in `folders_without_capsule_yaml`, `folders_unreadable` and `folders_with_running_capture`. Upgrade
  step: a script that scans a root holding a capture that stopped early now gets exit 1. Keep that
  folder, it is evidence: move it out of the capsule root.
