---
section: Fixed
---
- **Reading the knowledge graph no longer writes to its store.** `nova kg status`, `nova kg query`, `nova kg audit` and the dashboard's knowledge-graph reads now open the store read-only, so they no longer checkpoint it on close. A store whose checkpoint crashes Kuzu can still be read; ingesting into such a store still fails.
