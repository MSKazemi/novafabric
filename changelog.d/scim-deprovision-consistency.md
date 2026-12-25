---
section: Security
---

- **The last-admin guard no longer counts an admin that SCIM de-provisioned.** Without OIDC, the last
  admin who could still log in could be removed when another, inactive user had the `admin` role.
  That is refused now (SCIM and REST: 409; `nova server revoke-role`: exit code 2), and revoking the
  role of the inactive user never is.
- **SCIM `active: false` revokes roles and memberships for a user who is already inactive too.** Those
  given after the first deactivation stayed, and worked again after a reactivation.
- **A SCIM user `PATCH` or `PUT` acts on the user as it is when the whole request has arrived.** With two
  requests at the same time, an inactive user could keep a role, or an active one could miss the
  role of a group.
