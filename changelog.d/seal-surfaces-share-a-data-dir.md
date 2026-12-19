---
section: Changed
---

- **The REST server and the dashboard now keep seal proposals, approvals and bypasses in the
  directory `nova seal` uses.** `nova seal propose`, `approve`, `verify` and `bypass` use
  `$NOVAFABRIC_HOME`, else `$XDG_DATA_HOME/novafabric`, else `~/.local/share/novafabric`. The
  `/v0/seal/*` server routes and the dashboard's `/api/seal/*` routes used `$NOVAFABRIC_HOME`,
  else `~/.novafabric`, so with `NOVAFABRIC_HOME` unset a proposal made on the command line was
  invisible to them. They now follow the command line. **For a server or dashboard with
  `NOVAFABRIC_HOME` unset, seal bundles written earlier under `~/.novafabric/promote/` (for
  example a bypass created in the dashboard) are not read.** The first request that finds such
  bundles logs one warning naming both directories. Move them to the new directory, or set
  `NOVAFABRIC_HOME=~/.novafabric` to keep using the old one (the command line then uses it too).
  With `NOVAFABRIC_HOME` set nothing changes. The old directory is never read or moved.
