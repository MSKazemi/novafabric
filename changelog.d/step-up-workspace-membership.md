---
section: Security
---

- **Step-up now covers workspace memberships.** With `step_up.enabled` (experimental, off by
  default), `POST /v0/workspaces/{ws_id}/memberships` and
  `DELETE /v0/workspaces/{ws_id}/memberships/{principal}/{role}` require the same fresh
  authentication as the other role grant and revoke routes. An older OIDC or offline token
  gets 401 `step_up_required`. API keys and the local token stay exempt, as before.
