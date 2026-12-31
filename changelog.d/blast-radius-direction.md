---
section: Fixed
---

- Lineage blast radius stated its direction the wrong way round for captured lineage, where
  edges point from the dependent side to what it depends on. In the console, "What it
  affects" now asks upstream and "Where it comes from" downstream. The `nova kg
  blast-radius` help, the API description and the table titles now say what each direction
  lists; the command's flags and default are unchanged.
