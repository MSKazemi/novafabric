---
section: Security
---

- **Below `forensic`, a network event no longer keeps the query of the requested URL** (experimental).
  `network_events.jsonl` recorded the whole query, credentials included, unless a secret rule matched
  the value. At the `minimal` and `standard` levels its `url` is now the scheme, host, port and path, without the
  query, the fragment and `;name=value` path parameters. `forensic` and `air_gapped` record it as
  before. The `endpoint` of a model call is unchanged.
