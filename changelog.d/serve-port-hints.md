---
section: Fixed
---

- **`nova serve` prints a `--new-link` command that works for its own port** (experimental, like
  the command). On a port other than 4321 the hint lacked `--port`, so it failed as printed.
  When the port is in use, the command now also says what to do; the exit code is unchanged.
