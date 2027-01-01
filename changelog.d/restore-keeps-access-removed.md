---
section: Security
---

- **`nova restore` no longer lets removed access work again.** Revoked and rotated API keys, revoked
  offline tokens, deactivated and deleted SCIM users and disabled service accounts and webhooks are
  removed again from the restored `registry.db`, unless they were undone later, and removed roles,
  memberships, SCIM group memberships and webhooks are named. Before, the set's older registry replaced them and the restore reported success. If you
  restored a server's home, revoke again what you had revoked after that set was taken.
