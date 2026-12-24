---
section: Changed
---

- **`nova lineage import` and `nova kg ingest --all` build the NovaSeal log's Merkle tree once per run** (works
  today). They built it again for every sealed capsule. Each capsule is still checked against the log as it is at
  that moment: all its entry hashes and its stored root are read again, and the tree is built again when one
  differs, so an entry changed, a log cut short or a log replaced during the run is still found. With 40 capsules
  and a log of 20,000 entries, `nova lineage import` took 18 s instead of 25 s on a laptop; a small log gains
  little. A log in Postgres is checked as before.
