---
section: Security
---

- **More commands refuse a URL given where a local path is expected** (works today). Options that
  name a capsule store, a NovaFabric home, another local store or a database file could print a
  database URL with its password or create directories named after it. They now exit `2`, print no
  part of the value and create nothing. If you gave one of these options a database URL, delete the
  directory it may have left (its name starts with the URL scheme and `:`) and change that password
  if others could read it.
