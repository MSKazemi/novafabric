---
section: Added
---

- **The Evidence tab shows the frontier-safety records of a run** *(experimental)*. The panel is now
  **Records of a run**: one run id, one read, then a choice between *Media provenance* and *Frontier
  safety*. The second shows what `nova safety control show`, `nova safety tripwire list` and
  `nova safety signal list` print, with their `--action`, `--framework` and `--type` filters. An
  entry that does not fit the record shape is never printed; it is counted and named by its position.
