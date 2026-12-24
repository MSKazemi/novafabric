---
section: Security
---

- **`revoke_tenant_kek` follows legal holds and leaves an audit entry** (experimental, Python API).
  While a legal hold is active in any registry, or one cannot be read, a tenant that has a key file is
  not revoked (`TenantKeyHeldError`) and nothing is changed. A revocation appends one
  `tenant_key.revoke` entry to the hash-chained audit log before the key is deleted; `actor=` names who
  revoked it (`python-api` when not given).
