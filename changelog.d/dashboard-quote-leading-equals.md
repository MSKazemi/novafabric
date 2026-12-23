---
section: Fixed
---

- **The dashboard quotes a copied argument that starts with `=`.** zsh replaces a bare `=name` with
  the path of that command, so a quoted argument such as `'=ls'` could reach your program changed.
