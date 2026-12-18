---
section: Changed
---

- **The content search index now takes a limited amount of one run** (experimental): 32 MiB of text
  from its record files, records of up to 16 MiB and 1,000,000 values, and a `capsule.yaml` of up to
  4 MiB and 125,000 values. Model calls, tool calls and trace share the room. Record files are now
  read a line at a time, which lowers the memory indexing uses.
- **A content search says when its results are incomplete** (experimental): if a run it covers is only
  partly indexed, `nova search` and `GET /api/runs/search?scope=content|all` say so and name the run.
  `nova search --reindex` names these runs as well. To index more, raise
  `NOVA_CONTENT_INDEX_MAX_RUN_KB`, `NOVA_CONTENT_INDEX_MAX_LINE_KB`,
  `NOVA_CONTENT_INDEX_MAX_LINE_VALUES` or `NOVA_CONTENT_INDEX_MAX_MANIFEST_KB`, then run
  `nova search --reindex --all`.
