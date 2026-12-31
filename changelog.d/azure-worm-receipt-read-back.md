---
section: Fixed
---
- `novafabric.storage.AzureWormAdapter.put` no longer states a retention date it computed itself:
  `locked_until` is the end of the `Locked` immutability policy the stored blob reports, and `None`
  when it reports none or cannot be read. A container-level policy is not shown on a blob, so it
  also gives `None`.
