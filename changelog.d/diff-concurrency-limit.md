---
section: Changed
---

- **A shared `nova serve` answers at most 2 comparisons at once.** A further `GET /api/diff` is
  answered **503** with `Retry-After: 5`, before either run is read; send it again. A request counts
  while its comparison is being built, not while the response is sent. **This is a
  change of default behaviour there.** A local loopback server has no default limit, and `nova diff`
  has none. The new option `--max-diff-concurrency` and the variable
  `NOVA_SERVE_MAX_DIFF_CONCURRENCY` are honoured in both. The dashboard's comparison of several runs
  now sends one request at a time and asks again when the server is busy (#270).
