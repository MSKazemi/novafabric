---
section: Changed
---

- The server and dashboard capsule delete routes (experimental) now return an optional
  `not_erased` list naming configured stores that may still hold the run's data, as
  `nova capsule delete` does, and record it in the audit log. The two dashboard key-destruction
  routes return it when the key was destroyed. The dashboard shows such a result as an
  incomplete erasure. The field is absent when no such store is configured.
