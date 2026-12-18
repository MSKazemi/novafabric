---
section: Changed
---

- **The content search index now takes a limited amount of one run** (experimental): 32 MiB of text
  from its record files, and records of up to 16 MiB and 1,000,000 values. A run over a limit is
  indexed in part, the log names it, and `nova search --reindex` reports the records as skipped.
  Record files are now read a line at a time, which lowers the memory indexing uses. To index more,
  raise `NOVA_CONTENT_INDEX_MAX_RUN_KB`, `NOVA_CONTENT_INDEX_MAX_LINE_KB` or
  `NOVA_CONTENT_INDEX_MAX_LINE_VALUES`, then run `nova search --reindex --all`.
