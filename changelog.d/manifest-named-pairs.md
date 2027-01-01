---
section: Fixed
---

- `capsule.yaml` now also masks the value of a name and value pair whose name is a cookie
  header or an environment variable such as `DB_PASS`, `ROOT_PWD` or `JWT_SIGNING_KEY`, and the
  second item of a two-item list such as `["password", "…"]`. Values that are kept after the
  same name in text, such as a reference or a path, are kept. In a two-item list a second item
  that reads as an identifier, such as `sha256sum1`, is kept too.
