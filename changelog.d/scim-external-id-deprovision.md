---
section: Security
---
- **SCIM de-provisioning also matches `externalId`** (experimental). An OIDC token, offline token
  or API key whose subject is no stored `userName` is now refused when every user with that
  `externalId` is deactivated or deleted. Without OIDC, a SCIM change that would refuse
  the only admin in this way is answered `409`. Users deleted before this change are not matched by
  `externalId`. Role assignments under the `externalId` are not removed: revoke them if they
  should not come back with the user.
