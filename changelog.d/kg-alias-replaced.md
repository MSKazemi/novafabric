---
section: Fixed
---

- **`nova kg alias register` says which mapping it replaced,** with its source and date, and
  `nova kg alias list` refuses an unknown `--output` with exit code 2 instead of printing text.
  The date of a replaced alias is now that of the new mapping. The docs no longer suggest that
  ingest applies the alias table: it does not.
