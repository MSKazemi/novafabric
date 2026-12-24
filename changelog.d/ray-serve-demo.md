---
section: Added
---

- **One-command Ray Serve demo (experimental).** `examples/ray-serve-capture/demo.py` starts a
  synthetic endpoint on loopback, checks the client's capsule and the per-request receipts, crashes
  a replica, and compares p50 and p95 latency with and without capture. It needs no API key, GPU or
  internet access. It passed with Ray 2.61.0 on one machine.
  See [the example](examples/ray-serve-capture/README.md).
