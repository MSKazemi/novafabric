---
section: Fixed
---
- **Knowledge-graph reads open an existing store read-only.** `nova kg status`, `nova kg query`, `nova kg audit` and the dashboard's knowledge-graph reads no longer checkpoint the store on close. If Kuzu refuses a read-only open for a reason other than a lock, they open it for writing as before. A store whose checkpoint crashes Kuzu can be read as long as Kuzu opens it read-only; ingesting into it still fails, and in `nova serve` an ingest that ends the worker still disables the knowledge graph, reads included, until restart.
