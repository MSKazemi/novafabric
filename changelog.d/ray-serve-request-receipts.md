---
section: Added
---

- **Experimental Ray Serve request receipts.** `novafabric.adapters.ray_serve.capture_request`
  writes one metadata-only Run Capsule per handled request, from a bounded background queue. A streamed
  answer gets its receipt, and its outcome, when the stream ends, fails or is cancelled.
  Receipts can be dropped under load. Tested with stand-ins, not against a running Ray Serve.
  See [Ray Serve request receipts](docs/integrations/ray-serve.md).
