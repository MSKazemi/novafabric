---
section: Added
---

- **Client calls can be joined to Ray Serve receipts (experimental).** The Python function
  `novafabric.evidence.ray_serve_join.join_serve_evidence` matches the model calls in client
  capsules with receipts by `X-Request-ID`, counts an SDK call and its HTTP requests once, and
  marks an id used more than once as ambiguous. The client chooses the id, so a join is a
  correlation, not proof. See [Ray Serve receipts](docs/integrations/ray-serve.md).
- **Calls through the `openai` SDK record the reply's `x-request-id`** in the existing optional
  field `provider_request_id`, when the value is a plain identifier.
- **A Ray Serve receipt can record the model revision and image digest a deployment declares.**
  `capture_request` takes optional `model_revision=` and `image_digest=`. They are recorded as
  declared; no model files are read and nothing is verified.
