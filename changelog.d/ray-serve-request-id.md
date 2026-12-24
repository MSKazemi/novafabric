---
section: Added
---

- **Ray Serve request receipts can record the request id (experimental).**
  `capture_request(request_id=...)` takes a function that picks the id out of the handler's own
  arguments, for example the `X-Request-ID` header. Without it the id stays `unknown`. Checked
  against Ray Serve 2.61.0 on one machine.
  See [Ray Serve request receipts](docs/integrations/ray-serve.md#recording-the-request-id).
