---
section: Changed
---

- **`nova seal propose`, `approve`, `verify` and `bypass`, and `nova export-model-independence`,
  now default `--data-dir` to `$NOVAFABRIC_HOME` when that is set.** Else they use
  `$XDG_DATA_HOME/novafabric` when that is an absolute path, else `~/.local/share/novafabric`
  as before. **This is a change of default for anyone who sets `NOVAFABRIC_HOME`:** their
  proposals, approvals and bypasses were read from and written to `~/.local/share/novafabric`
  and are now looked for under `$NOVAFABRIC_HOME/promote/`. Move them or pass
  `--data-dir ~/.local/share/novafabric` to keep the old place. With neither variable set
  nothing changes. The directory is now worked out when the command runs, not when the program
  starts, so a process that changes `HOME` is followed; the server config
  (`~/.config/novafabric/server.yaml`), the stored credentials and the support-bundle
  collector get the same treatment with no change of location.
