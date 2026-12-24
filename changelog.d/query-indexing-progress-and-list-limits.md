---
section: Changed
---

- **The dashboard shows how far a shared server is with indexing** (works today). The first query over
  runs that are not indexed yet starts one background job on the server. Until it is done, `/api/query`
  and widgets answer 503 with `Retry-After` and `indexing: {done, total}`, and the dashboard shows
  "Indexing N of M runs, retrying…" and asks again, up to 24 times. A query over the limits says how to
  narrow it, and cut query answers, widgets and filter suggestions say why (`truncated_reasons`).
  `nova query` shows its indexing progress on a terminal.
- **More answers are bounded and say so** (works today): the alert digest and the dashboard audit report
  (`truncated`, a note, `-partial` in the CSV name), one page of `GET /api/audit` (8 MiB of the log),
  saved views and dashboards (500 files of a kind). **`GET /api/holds` is a 413 over 16 MiB of ledgers,
  `GET /v0/usage` over 10,000 workspaces, its export over 100,000 rows, and a SCIM group change over
  100,000 members.** The background knowledge-graph ingest works in batches, keeps other requests
  running and holds each run to the read limits. The server admin guide has all limits in one table.
- **Listing a large runs directory takes about a quarter of the CPU time** (works today): the overview, the
  analytics summary and the reports list every run on each request.
- **A query over a time window counts copied and restored runs** (works today). A shared server left out
  a run whose folder had an old date, and `/api/filter/runs` still said `complete: true`. It now goes by
  the start time in the run's manifest, and reads a run whose start time is not certain.
- **Long request texts no longer hide other data** (works today). `POST /api/holds` answers 400 for a
  reason over 4,000 characters, and `GET /api/holds` shows an older, longer one cut. Audit records keep the
  first 10,000 characters of each request text, and `GET /api/audit` shows a placeholder for an entry
  over 8 MiB, which it passed over before.
