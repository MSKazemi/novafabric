---
section: Security
---

- **`nova server` writes changes to who has access to the hash-chained audit log** (experimental).
  Workspace membership grant and revoke, service-account create and disable, offline-token
  revocation, and the role and membership changes made by SCIM were recorded only in logs that are
  not tamper-evident. The new event types are `membership.grant`, `membership.revoke`,
  `service_account.create`, `service_account.disable` and `offline_token.revoke`; SCIM role changes
  use `role.assign` and `role.revoke`. When the log cannot be written, a grant or a new service
  account is refused with 503, and a revoke or disable goes ahead and answers
  `audit_recorded: false`. SCIM changes are not refused. Changes made before the upgrade are not
  added. Check your SIEM filters for the new types. An older release cannot read the new types: it
  reports those lines as unreadable, although the chain still verifies.
