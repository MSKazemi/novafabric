---
section: Fixed
---

- **The console diff view says what it could not compare.** Like `nova diff`, it now names the model
  and tool calls that capture did not record, per run, and the request settings that were not compared
  (a run did not record them, or the two were digested under different content-digest keys). Before, a
  comparison with such parts looked complete there.
