---
section: Fixed
---

- **An asset whose name holds `/` can be viewed, compared, promoted, evaluated, rolled back and
  deleted over `nova serve`.** These routes answered 404 for a name such as `org/search`, which
  registration accepts. Send the name percent-encoded (`org%2Fsearch`).
- **Three kinds of bad input are refused with a message.** A spec value that JSON cannot store
  (`!!binary` data that is not UTF-8) now fails `nova validate`, `nova register` and
  `POST /api/assets` (422) instead of ending in a traceback or a 500. `nova comment add` on an
  `asset://` subject refuses an asset that is not registered with that type, and `--kind` may be
  left out. `nova list` exits 2 for an unknown `--type` or `--status` instead of answering that
  no assets were found.
