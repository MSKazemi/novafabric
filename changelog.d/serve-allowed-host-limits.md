---
section: Changed
---

- **Listing a host turns the comparison limits on.** A `nova serve` with `--allowed-host` or
  `NOVAFABRIC_SERVE_ALLOWED_HOSTS` set is treated as a shared server, so `GET /api/diff` and
  `GET /api/runs/{run_id}` apply their default limits there, also on a loopback bind (#270).
