---
section: Changed
---

- **The content search index now takes a limited amount of one run** (experimental): 32 MiB of text
  from its record files, records of up to 16 MiB and 1,000,000 values, and a `capsule.yaml` of up to
  4 MiB and 125,000 values. Model calls, tool calls and trace share the room. Record files are now
  read a line at a time, which lowers the memory indexing uses.
- **The runs list reads a `capsule.yaml` of up to 4 MiB** (`NOVA_INDEX_MAX_MANIFEST_KB`). A larger
  run is listed with status `unreadable`, under its directory name. A `capsule.yaml` close to 4 MiB
  is slow to index: about 12 seconds and 193 MB of peak memory, measured once on a laptop.
- **A content search says when its results are incomplete** (experimental): if a run it covers is only
  partly indexed, or holds a record searchable only up to the 64 KiB document limit, `nova search`
  and `GET /api/runs/search?scope=content|all` say so and name the run.
  `nova search --reindex` names these runs as well. To index more, raise
  `NOVA_CONTENT_INDEX_MAX_RUN_KB`, `NOVA_CONTENT_INDEX_MAX_LINE_KB`,
  `NOVA_CONTENT_INDEX_MAX_LINE_VALUES` or `NOVA_INDEX_MAX_MANIFEST_KB`, then run
  `nova search --reindex --all`.

  **Upgrade:** run `nova search --reindex --all` once. Runs indexed by an earlier version are not read
  again on their own, so until then a search does not report the records cut in them.
