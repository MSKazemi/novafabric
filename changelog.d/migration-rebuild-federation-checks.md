---
section: Fixed
---

- **`nova lineage-store migrate` refuses a Parquet file that holds no edge records.** A row without
  an edge id, type or endpoint used to be committed as an empty edge and reported `ok`; now nothing
  is written (deprecated path, works today).
- **A metadata rebuild that lost capsules no longer reports success.** When a chain cannot be
  replayed or a commit cannot be written, `nova rebuild-metadata-db` prints `Incomplete` and exits 1,
  and `POST /api/admin/rebuild-metadata-db` answers `ok: false` with a `failures` count (works today).
- **A shard row without a `node_id` marks a federated lineage answer `partial`.** Rows are merged on
  that key, so such rows from different nodes used to collapse into one (experimental).
