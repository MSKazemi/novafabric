---
section: Added
---

- **Experimental Ray Serve request receipts.** `novafabric.adapters.ray_serve.capture_request`
  writes one metadata-only Run Capsule per handled request, from a bounded background queue. A
  streamed answer gets its receipt, and its outcome, when the stream ends, fails or is cancelled.
  Its `outcome_scope` is then `stream_end`, and `handler_return` for a method that returns a
  complete answer. Receipts are dropped under steady load: 1452 of 3120 were kept in a first trial.
  Run against Ray Serve 2.61.0 on one machine. See [Ray Serve request
  receipts](docs/integrations/ray-serve.md).
