---
section: Security
---

- **Creating a SCIM user with `active: false` de-provisions a `userName` that already has roles.** Its
  credentials were refused from then on, but the last-admin guard was not asked, so without OIDC the
  last admin could be locked out. That create is a 409 now and changes nothing. In other cases the
  roles and memberships are revoked, as `active: false` does for an existing user.
- **A SCIM group `PATCH` or `PUT` acts on the group as it is when the whole request has arrived.** A
  member added at the same time could lose the membership and keep the group's role.
