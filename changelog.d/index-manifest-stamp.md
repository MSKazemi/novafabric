---
section: Changed
---

- **`nova serve` starts without reading every capsule manifest again.** The runs index now
  remembers the size, times and inode of the `capsule.yaml` each row was made from, in a new
  column of its own cache table, and a start reads only the manifests that are new or
  changed. The first start after an upgrade still reads all of them. Only the start of
  `nova serve` relies on this: `nova ingest-capsule --all` and the dashboard's reindex read
  every manifest and repair a wrong row, and seals, verification, holds, retention and
  deletes never look at it.
