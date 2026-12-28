---
section: Fixed
---

- **A capsule that lost its `capsule.yaml` no longer drops out of `export-blob` or
  `lineage import` without a word.** A scan now names each folder that holds capsule records or
  `.seal/` and no `capsule.yaml`, and exits 1. `export-blob` still writes the other capsules, lists
  the folders in the manifest (`extensions["dev.novafabric.left_out"]`, unsigned) and `nova verify`
  prints them; it names a folder it cannot read the same way. `POST /api/lineage/import` answers
  `"ok": false` with `folders_without_capsule_yaml`. A capture that still runs is listed and changes
  neither the exit code nor `ok` (not on Windows, which has no run lock). Upgrade step: a script that
  scans a root holding a capture that stopped early now gets exit 1. Keep that folder, it is evidence:
  export the finished capsules by id with `-c`, or move the folder out of the capsule root. A
  distributed capsule (`capsule.json`, no `.seal/` and no capture streams) is not named.
