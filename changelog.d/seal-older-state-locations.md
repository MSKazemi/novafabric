---
section: Fixed
---

- **Seal proposals, approvals and bypasses kept where earlier releases put them are visible again.**
  With `NOVAFABRIC_HOME` unset, `nova seal`, the server, the dashboard and
  `nova export-model-independence` now also read, and never write, `~/.novafabric` (the server and
  the dashboard) and `~/.local/share/novafabric` (the command line, when `XDG_DATA_HOME` points
  elsewhere). New bundles go to one directory, as before. Upgrading: a bypass or approval kept there
  counts again, after the same signature, policy, expiry and audit checks as any other.
  The new `nova seal migrate-bundles` lists what is only in an older location and, with `--apply`,
  copies it; nothing is moved, deleted or overwritten. A named `--data-dir` is read on its own, and
  nothing changes with `NOVAFABRIC_HOME` set.
