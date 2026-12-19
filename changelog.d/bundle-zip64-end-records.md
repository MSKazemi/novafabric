---
section: Security
---

- **Evidence Bundle verification compares the ZIP64 end records with the rest of the
  archive.** `nova verify`, `nova serve` and the browser verifier now refuse a bundle whose
  ZIP64 records and end record state different things. `nova verify` also accepts a bundle
  whose end record repeats the ZIP64 values, which it refused before; the browser verifier
  reports any consistent ZIP64 bundle as not verified.
