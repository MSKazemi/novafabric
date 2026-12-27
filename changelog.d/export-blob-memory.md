---
section: Fixed
---

- **`nova export-blob` no longer keeps the whole batch in memory.** It holds one packed capsule at a
  time, so peak memory no longer grows with each capsule added. Each capsule that has to be written is
  packed a second time. If one of those changes between the two, the export fails and writes no
  manifest; run it again. The blobs and the manifest format are unchanged.
