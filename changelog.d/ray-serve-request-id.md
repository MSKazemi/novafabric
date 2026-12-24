---
section: Added
---

- **Ray Serve request receipts can record the request id (experimental).**
  `capture_request(request_id=...)` takes a function that picks the id out of the handler's own
  arguments, for example the `X-Request-ID` header. Without it the id stays `unknown`. Tested with
  stand-ins, not against a running Ray Serve.
  See [Ray Serve request receipts](docs/integrations/ray-serve.md#recording-the-request-id).
