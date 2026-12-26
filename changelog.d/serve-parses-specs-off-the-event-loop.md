---
section: Fixed
---

- **A large asset spec no longer stops `nova serve` from answering other requests.** Validating or
  registering a spec of several megabytes held the server for many seconds. Specs are now parsed
  one at a time in a separate thread.
