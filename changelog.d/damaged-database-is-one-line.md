---
section: Fixed
---

- **A damaged registry or alias database is one error line, not a traceback.** When the file is not a SQLite
  database, or its content is damaged, a command that opens it now prints `error: cannot use a database: …` with the
  folder to check and exits `2`. Before, `nova list`, `nova register`, `nova lineage` and `nova kg alias` ended in a
  Python traceback and exit `1`. `nova capture` still writes the capsule, as before.
