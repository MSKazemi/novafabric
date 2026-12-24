---
section: Security
---

- **A URL given where a local path is expected is refused** (works today). `nova search` took a
  database URL for a file name, answered "No matches" with exit `0` and created directories named
  after the URL. It now exits `2`, prints no part of the URL and creates nothing, for `--db-path`,
  `NOVAFABRIC_DB_PATH` and `--capsule-dir`; the other commands that check a database or directory
  path, and `nova capture --output-dir` and `nova init --home`, refuse a URL the same way. If you
  ran `nova search` with a database URL, delete the directory it left (its name starts with the
  URL scheme and `:`) and change that password if others could read the directory.
