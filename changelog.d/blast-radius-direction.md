---
section: Fixed
---

- Lineage blast radius stated its direction the wrong way round for captured lineage, where edges
  point from the dependent side to what it depends on. In the console, "What it affects" now asks
  upstream and "Where it comes from" downstream. The `nova kg blast-radius` help and the API
  description now say what each direction lists, and the table titles name the direction; the
  command's flags and default are unchanged.
