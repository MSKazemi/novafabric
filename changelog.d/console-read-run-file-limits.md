---
section: Security
---
- **The console reads of a trend and of a session hold each file to 16 MiB** (experimental),
  like the other console reads. A trend leaves out a run with a larger model-call or score log
  and says so; a session with a member whose model-call log is larger, or with a larger
  `session.json`, is answered 413, and the session list counts it as unreadable. `nova trend`
  and `nova session` read files of any size, as before.
