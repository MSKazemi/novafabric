---
section: Fixed
---

- **A command form can give a repeatable option more than one value.** A field for an option such as
  `--score` or `--evidence-ref` held one value, so a second one had to be added by hand in the terminal.
  It now takes one value per line, writes the option once for each, and a check that runs on the server
  is sent the list (experimental).
