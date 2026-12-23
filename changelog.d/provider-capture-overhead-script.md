---
section: Added
---

- **A script measures what capture adds to OpenAI-compatible and Gemini SDK calls (experimental).**
  `scripts/bench_capture_overhead_providers.py` runs the same workload against a loopback provider
  with and without `nova capture` and reports the paired differences. The documentation now also
  says that no vendor API has been live-validated.
