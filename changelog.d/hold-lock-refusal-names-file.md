---
section: Fixed
---

- When a legal-hold lock cannot be taken, the HTTP answer of placing or releasing a hold, deleting or
  redacting a run and erasing a data subject now names the lock file, the cause and what to change. The
  file is written relative to the data folder, so no server path is in the answer.
