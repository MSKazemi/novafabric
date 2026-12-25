---
section: Changed
---

- **The [SLO catalog](docs/slo.md) has new measured values, all from one AWS c7i.2xlarge VM (8 vCPU) on
  2026-12-25.** The persistent index of `nova query` is 4.66 times as fast as a full scan at 2,000 capsules;
  a policy decision takes at most 24.1 ms (p99); recluster costs 0.151 ms per node and a cluster load 1.43 ms
  (p99) up to 4,000 nodes; capture adds 0.811 ms to an instrumented call (the worst median of three call
  lengths); row-level security adds at most 4.24 % to the median read with 4 to 32 clients. Lineage bulk copy stores 1180 edges/s in batches of 500 and 1610 in batches
  of 2,000: both miss our own objective of 10,000. The documentation of `nova lineage consume` said that
  batches of 2,000 reach it, and is corrected. New entries: `nova seal log verify` on 1,000,000 entries
  (8.37 s on SQLite, 6.85 s on Postgres) and the diff of two runs of 100,000 model and 100,000 tool calls
  (9.39 s). The earlier values came from other hardware and partly from another method, so a difference
  shows neither a regression nor an improvement. The cost of one full capture keeps its value of
  2026-08-28: the new measurement was too noisy to replace it.
