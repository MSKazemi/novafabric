---
section: Added
---

- **A script to check the OTLP trace export on a real Langfuse v4 (experimental).**
  `integrations/langfuse/live/check.py` starts a pinned, self-hosted Langfuse 4.104.0 on a throwaway
  machine, exports synthetic runs, reads them back through Langfuse's public API and prints `PASS` or
  `FAIL` per check, including an export while Langfuse is down and a lost answer. All
  18 checks passed on one Linux machine on 2026-12-24. `overhead.py` beside it measures the cost: there,
  a run of 50 calls to a stand-in model took 0.57 s plain, 0.92 s with Langfuse's SDK, 1.59 s under
  `nova capture` and 1.85 s with both, most of the difference once per run and not per call
  ([how to run them, and the tables](integrations/langfuse/README.md)).
