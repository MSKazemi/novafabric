---
section: Fixed
---

- **A damaged database file is refused in one line.** `nova kg alias list|register`,
  `nova kg entity-queue list|approve|reject|stats`, `nova seal verify --db` and
  `nova seal log verify --db` ended in a Python traceback when the file was not a SQLite database.
  They now name the file and exit `2`. The file is not changed.
