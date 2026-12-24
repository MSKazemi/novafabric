---
section: Changed
---

- **`nova <command>` imports only the module of that command** (works today). Every start of `nova`
  imported all of its commands and built all of their options. `nova --help`, shell completion and a
  misspelt command still load the whole table, and every help page is unchanged.
