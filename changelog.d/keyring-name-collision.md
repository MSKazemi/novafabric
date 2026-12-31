---
section: Security
---
- A keyring name whose key file belongs to a different name (`a_at_b` for `a@b`) is now refused
  instead of silently using that key. The name a new key is made for is recorded beside it.
  A key made before this change has no record, so for it only a name spelled with `_at_` is refused: two names
  that differ in `/` against `_` still share such a key.
- `nova backup create --include-keys` carries those name records with the keys.
