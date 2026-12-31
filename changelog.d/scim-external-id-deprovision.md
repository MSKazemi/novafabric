---
section: Security
---
- **SCIM de-provisioning also matches `externalId` for OIDC tokens** (experimental). An OIDC
  token whose `sub` is no stored `userName` is now refused when every user with that
  `externalId` is deactivated or deleted. Users deleted before this change are not matched by
  `externalId`.
