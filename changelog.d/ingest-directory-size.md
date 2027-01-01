---
section: Security
---
- **`nova server` bounds an uploaded archive's directory before reading it** (experimental). The entry limit was checked only after every entry had been loaded, so an archive with very many entries could use gigabytes of memory. A central directory larger than 512 bytes for each of `ingest.zip_max_entries` is now refused with `422 zip_guard_violation` first.
