---
section: Security
---

- **What is read of a backup set's manifest is bounded (works today).** `nova backup verify`, `nova restore` and the list
  of sets read it up to 64 MiB, or 256 times the size of the set's file where that is more, and refuse a manifest object
  of more than 1,000 keys. A manifest with many bad members is refused at the first one. A crafted set of a few hundred
  kilobytes could make them use hundreds of megabytes. `object_store_manifest.json` is read within the same limits.
  `nova backup create` writes no set over them: a store with very many files that have long names and little content
  now gets `No set was written`; shorten or move those files.
