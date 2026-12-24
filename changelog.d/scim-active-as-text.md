---
section: Fixed
---

- **SCIM reads `active` as the text `"False"` or `"True"` when a user is created or replaced**, as it
  did in a `PATCH`. A create with `"active": "False"` was refused with a 400.
