---
section: Added
---

- **`PUT /scim/v2/Users/{id}` (experimental).** An Okta custom app sends every user update as a `PUT`,
  the deactivation included. The server answered 405, so the user stayed active and kept the roles.
  `active: false` now revokes the roles and memberships as a `PATCH` does. Without `active` the user
  stays as it is. The `userName` cannot change: another one is a 400, except with `active: false`,
  which counts and keeps the stored name. After the update, send the deactivations that failed
  again, or compare `GET /scim/v2/Users` with your identity provider.
