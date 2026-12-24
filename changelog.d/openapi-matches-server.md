---
section: Fixed
---

- **`api/openapi.yaml` states what `nova server` answers on every `/v0` route** (works today): the
  refusals (400, 401, 403, 404, 409, 413, 422, 429, 500, 501, 503), the fields of each response,
  the real media types, `Retry-After` and the other headers, the bearer credential, the
  `X-NovaFabric-Workspace` header and the request bodies that were missing. The TypeScript types
  are regenerated from it, so responses that were free-form objects now have named fields. No
  route, status code or field was removed. The `/scim/v2` operations are not covered yet.
- **`POST /v0/assets` and `POST /v0/capsules/{run_id}/scores` answer 400, not 500, for text they
  cannot store**: a `spec_yaml` that is not a string, or a string with a lone surrogate such as
  `"\ud800"`. `nova score submit` and the local dashboard refuse such a score the same way.
