---
section: Fixed
---
- **More routes read capsules and other documents off the event loop.** In `nova serve`
  these include the compliance, lineage and AI-BOM exports, the compliance audit, ledger,
  energy, eval, redaction, topology seeding and policy routes, and finding a run by a
  manifest `run_id` that differs from its directory name; in `nova server`, the seal
  proposals and verify routes, the registration suggestions and score submission.
  `POST /api/ingest-capsule` of `nova serve` reads and indexes in a thread too; with
  `all` it now commits capsule by capsule, so an ingest that stops part way keeps the rows
  it wrote. Many of these now run one at a time in one thread, so a long one delays the
  others of that group, not the rest of the server. Routes that write the registry database (asset register, eval, promote,
  rollback, approve and unregister, and run reindex) still do so on the event
  loop. They now wait, without holding the server, until a running job of that group, a
  lineage import for one, has finished: a write that met the import's transaction could stall
  every request and make the import answer that it had imported nothing. A large JSON
  request body still holds the loop while it is parsed.
