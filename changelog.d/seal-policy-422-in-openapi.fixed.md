---
section: Fixed
---

- **The API documents name the 422 of the seal policy and verify routes** (works today). `GET /v0/seal/policy` and
  `POST /v0/seal/{capsule_id}/verify` answer 422 when the promotion policy cannot be read or its store cannot be used, but
  `api/openapi.yaml` and the TypeScript SDK types did not say so. For the same routes of `nova serve`,
  `api/openapi-dashboard.yaml` named only the body of a request that does not match its schema, not the text that they
  answer. Nothing a route answers has changed.
