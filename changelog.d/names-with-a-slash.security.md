---
section: Security
---

- **A role or workspace membership of a name that holds a `/` can be removed** (experimental).
  Send the `/` as `%2F`, as the console does. This holds for `nova server` and the dashboard's
  role route.
- A delete of a role or membership with a slash after the role answers 404. It is not redirected.
- A SCIM group `PUT` with an empty `displayName` that removes a member is applied, and the group
  keeps its stored name.
