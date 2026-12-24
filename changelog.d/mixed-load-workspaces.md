---
section: Added
---

- **The mixed-load script can upload as several workspaces and check that they stay apart
  (experimental).** `scripts/bench_mixed_load.py --workspaces N` gives each workspace of
  `nova server` its own API key, asks with one key for what is another's while the load runs, ends
  the run when such a request is answered, and compares what each workspace was metered for with
  what is stored. A kind of request that never got its refusal is a `FAIL` too. See
  [Mixed load](docs/ops/mixed-load.md#workspaces).
