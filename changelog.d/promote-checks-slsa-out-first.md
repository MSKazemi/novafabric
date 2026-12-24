---
section: Fixed
---

- **`nova promote direct --slsa-provenance` checks the output path before it promotes.** With a path that cannot be
  written, the asset was promoted, the provenance was not written, and the same command could not be run again because
  the asset had already moved. The command now exits `2` and the asset keeps its status.
