---
section: Changed
---

- **A new user, group, organization, workspace, role subject, workspace member or API key owner name of more than
  1,024 characters is refused** (400 for SCIM, 422 elsewhere). The check of a very long name held
  the server for a second or more. Stored names can still be read and removed.
