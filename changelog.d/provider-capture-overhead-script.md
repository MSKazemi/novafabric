---
section: Added
---

- **A script measures what capture adds to OpenAI-compatible and Gemini SDK calls (experimental).**
  `scripts/bench_capture_overhead_providers.py` runs the same workload against a loopback provider
  with and without `nova capture` and reports the paired differences. The first result is in
  `docs/benchmarks.md`: `nova capture` added 2.3 to 2.8 seconds to a run on one machine, almost
  all of it outside the calls. The documentation now also says that no vendor
  API has been live-validated.
