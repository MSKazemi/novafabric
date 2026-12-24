---
section: Fixed
---

- **`nova eval export-inspect` keeps the sample ids and epochs of the imported log.** Samples were
  renumbered 1, 2, 3 with epoch 1, so an export could not be matched to its source.
  `nova eval import-inspect` now writes them to `extensions/org.inspect/import.json` (`samples`),
  with secrets masked. Import the log again to get them for a capsule imported earlier.
