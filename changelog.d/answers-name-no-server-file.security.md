---
section: Security
---

- **Error answers about specs, dashboards and saved views no longer name a file of the server.**
  A refused spec (asset registration and spec validation, in `nova serve` and `nova server`) calls
  the submitted text `spec_yaml` instead of naming the server's temporary file, and a failure to
  read it back answers a fixed text with an error reference. A dashboard validator whose packaged
  schema is missing answers the same way instead of naming the installation directory. An unknown
  saved view no longer shows the views folder, and a view added while the list is read can no
  longer make a caller below admin see a warning about another file. The details are in the server
  log.
