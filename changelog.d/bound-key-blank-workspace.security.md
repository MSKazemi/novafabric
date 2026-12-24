---
section: Security
---

- **An API key whose stored workspace name is empty is no longer treated as an unbound key** (experimental). With
  `api_keys.enforce_workspace_binding` on, it now gets `403 workspace_binding_invalid`, as any key bound to a workspace
  that does not exist. Create a new key without a workspace, or with the right one. With the setting off, which is the
  default, nothing changes.
- **Creating an API key with an empty workspace name is refused** (experimental). `nova server api-key create` exits 1
  and `POST /v0/api-keys` answers 400, and no key is stored. A workspace that does not exist yet is still accepted.
