---
section: Fixed
---

- **The REST server and the dashboard now keep seal proposals, approvals and bypasses where
  `nova seal` does.** `nova seal propose`, `approve`, `verify` and `bypass` used
  `$NOVAFABRIC_HOME`, else `$XDG_DATA_HOME/novafabric`, else `~/.local/share/novafabric`, while
  the `/v0/seal/*` server routes and the dashboard's `/api/seal/*` routes always used
  `$NOVAFABRIC_HOME`, else `~/.novafabric`. With `NOVAFABRIC_HOME` unset a proposal made on the
  command line was therefore invisible to the server and the dashboard. They now all use the
  command line's directory. **A server or dashboard run with `NOVAFABRIC_HOME` unset now looks
  in `~/.local/share/novafabric/promote/` (or `$XDG_DATA_HOME/novafabric/promote/`) instead of
  `~/.novafabric/promote/`**: a bypass created through the dashboard before this change is no
  longer found there until it is moved. With `NOVAFABRIC_HOME` set nothing changes.
