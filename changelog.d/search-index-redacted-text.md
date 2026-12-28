---
section: Security
---

- **Text removed by `nova redact` stayed in content search.** After a redaction (CLI or
  `POST /api/runs/{run_id}/redact`), search snippets and `registry.db` still held the old text, and
  `nova search --reindex` or server ingest did not read the run again. A redaction now reads the run
  again and rewrites its runs-list row, lineage rows and query-cache rows. NovaFabric now overwrites
  what it deletes in the local SQLite databases and merges the search index after a redaction, while
  other writers go on; redacting a copy of a run leaves the original's entries. Rewritten capsules
  are re-read by `--reindex` and ingest. These steps reduce what is left of removed text and may not
  remove all of it: only `nova search --reindex --all`, run with every server, capture and sweep
  stopped, rebuilds the search index so that removed text is gone from it. The console says when the
  copies of a redacted run could not be rewritten. For what an earlier release left, run
  `nova redact <capsule>` again on each capsule you redacted with it, then
  `nova search --reindex --all`, then delete old backups of `registry.db`.
