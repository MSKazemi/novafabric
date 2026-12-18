---
section: Changed
---

- **A shared `nova serve` now limits the size of a run comparison.** `GET /api/diff` answers **413** when
  the two runs together hold more than 100,000 model-call and tool-call records, **or** more than
  60,000,000 bytes of those record files. A server is shared when it binds anything but loopback, has OIDC
  configured (`NOVA_OIDC_ISSUER`, `NOVA_OIDC_CLIENT_ID`), or the request carries a reverse-proxy header.
  **This is a change of default behaviour there:** such comparisons were answered before. A local loopback
  server has no default limit, like `nova diff`. `--max-diff-calls`, `--max-diff-bytes`,
  `NOVA_SERVE_MAX_DIFF_CALLS` and `NOVA_SERVE_MAX_DIFF_BYTES` are honoured in both. To compare long agent
  runs on a shared server, raise the byte limit and size server memory for it (#270).
- **The dashboard Diff tab shows that message.** It asks for each run's records only after the comparison
  is answered, one at a time and once per run, and reuses them on Swap (#270).
- **`GET /api/diff` and `GET /api/runs/{run_id}` are sent in chunks**, with the same body and headers, to
  use less server memory on long runs (#270).
