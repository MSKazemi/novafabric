---
section: Fixed
---

- **The dashboard's EU AI Act export shows the gaps in an export.** Rows from an incomplete capture are
  labelled, and a notice gives the number and names of directories left out for lack of a `capsule.yaml`.
- **A policy `--db` that looks like a database address without a scheme is refused** (`nova policy sign`
  and `list`, `nova seal propose`, `verify` and `bypass`), instead of creating a file named after the
  password. An existing file of that name can still be read; prefix a new file name with `./`. The message
  repeats no part of the value.
