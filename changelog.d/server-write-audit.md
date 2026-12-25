---
section: Security
---

- **`nova server` routes that changed something without an audit record now write one.** Registering
  and promoting an asset, uploading a capsule, exporting evidence, scheduling and cancelling a replay,
  flushing the JWKS cache, the device sign-in demo, a verified SAML sign-in and every SCIM group change
  are recorded, by identifier only.
  When the log cannot be written, a route now answers `503 audit_unavailable` before acting; a record
  lost after it acted is `audit_recorded: false` on the answer, where it used to be a `500`.
  Revocations, SCIM changes and a webhook update that only disables go ahead whatever the log says.
  A new API key or service-account token whose record was lost is not handed out: it is withdrawn
  (`503 credential_withdrawn`; a rotation is undone), or, if that fails, named as still live
  (`503 credential_not_withdrawn`). A device token that cannot be recorded is not issued. A caller's
  subject in the dashboard audit log is masked and cut like the other fields. See
  [Audit records of `nova server` routes](docs/api-reference.md#audit-records-of-nova-server-routes-experimental).
