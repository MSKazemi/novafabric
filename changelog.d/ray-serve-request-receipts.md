---
section: Added
---

- **Experimental Ray Serve request receipts.** `novafabric.adapters.ray_serve.capture_request`
  writes one metadata-only Run Capsule per handled request, from a bounded background queue.
  Receipts can be dropped under load. Tested with stand-ins, not against a running Ray Serve.
  See [Ray Serve request receipts](docs/integrations/ray-serve.md).
