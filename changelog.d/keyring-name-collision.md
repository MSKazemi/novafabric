---
section: Security
---
- A keyring name whose key file belongs to a different name (`a_at_b` for `a@b`) is now refused
  instead of silently using that key. The name a new key is made for is recorded beside it.
- `nova backup create --include-keys` carries those name records with the keys.
