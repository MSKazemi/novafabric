---
section: Changed
---

- **A new SCIM user or group name, or a role subject given to `nova serve`, of more than 1,024
  characters is refused** (400 for SCIM, 422 for the role). The check of a very long name held the
  server for a second or more. The `/v0` routes of `nova server` already refused a name of more than
  256 characters. Stored names can still be read and removed.
