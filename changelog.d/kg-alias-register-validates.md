---
section: Fixed
---

- **`nova kg alias register` refuses an alias that no lookup can find.** A mistyped `--type`, a `--confidence` outside
  0 to 1, and an empty alias or canonical name were stored and reported as registered. They now exit `2` and nothing is
  written.
