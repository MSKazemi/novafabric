---
section: Fixed
---

- **Shared `nova serve`: a query reads a bounded part of the runs** (works today). `/api/query`,
  dashboard widgets and the filter bar read runs one at a time instead of holding all of them in
  memory, and one request reads at most 10,000 runs and 200,000 model calls and scores. **A query or
  widget over that is now a 422 that names the limit, not a total over part of the runs; while a new
  store is being indexed it is a 503 with `Retry-After`.** The filter bar lists the newest runs and says
  why others are missing. A local server and `nova query` have no limit unless one is set. `/api/query`
  no longer blocks other requests while it reads.
- **More lists say when rows are left out** (works today): the evaluation, policy, seal and evidence
  reports (`truncated`, a note, and `-partial` in the CSV name), the subject proof, the policy list and
  an agent's knowledge-graph edges. Seal proposals (`nova serve` and `nova server`), topology clusters and
  the release comparison are refused with 413 over 10,000 rows. A capsule comparison no longer reads a
  `capsule.yaml` over the index limit. The deprecated offset cursor of `GET /v0/assets` reads one page
  instead of the whole table.
