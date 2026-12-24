---
section: Added
---

- **A script puts a mixed load on a real `nova serve` and `nova server` and says what gives first
  (experimental).** `scripts/bench_mixed_load.py` runs captures, OTLP ingest, spool drain, capsule
  uploads, lineage queries and dashboard reads at the same time, with more clients at every step,
  then checks that every accepted run and spool event is stored once, that nothing refused is
  stored and that no reader was shown a half-written run. `--smoke` takes about a minute and needs
  no container. A run ended by `kill` or a closed terminal removes its servers, containers and secrets,
  and no key is on a command line. See [Mixed load](docs/ops/mixed-load.md).
