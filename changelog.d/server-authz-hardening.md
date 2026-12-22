---
section: Security
---

- **The server no longer runs a capsule's recorded command unless the operator allows it.**
  `POST /v0/replays` with mode `mocked` now answers `403 server_execution_disabled`. To keep using it,
  set `replays.allow_mocked: true` (`NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED`); it then also needs the
  `admin` role. `forensic` and `dry_run` are unchanged, and so is `nova replay`.
- **SCIM de-provisioning now applies to OIDC tokens and memberships.** A deactivated or deleted user's
  OIDC token is refused (`401`) when its `sub` equals the SCIM `userName`, and the user's workspace and
  organization memberships are removed. Reactivation does not restore them; grant them again.
- **A workspace-bound API key is held to its workspace** when
  `api_keys.enforce_workspace_binding` is on: other workspaces' `/v0/workspaces/{ws_id}` routes, creating
  rotating or revoking a key not bound to the same workspace, creating service accounts, and managing
  a webhook that is not scoped to the same workspace answer `403 workspace_binding_mismatch`. API-key
  and webhook listings show only that workspace's entries.
  Not limited by the binding yet: usage reports, workspace and service-account listings, roles and
  organization routes.
