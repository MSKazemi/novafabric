---
section: Security
---

- **`nova replay --mode intervention` no longer reports a tool as denied and then runs it.** That
  mode intercepts no tool, so `--dry-run` now lists each recorded call as `[LIVE]` (`[NOT RUN]`
  when nothing would be re-executed) and says that `replay.yaml` and the `--allow-*` flags do not
  apply. **Behaviour change:** a `replay.yaml` `allow: false` now makes an intervention, and its
  dry run, refuse to start (`ToolOverrideUnenforceable`, exit 3) unless you pass `--permissive`,
  and a `replay.yaml` override that cannot be read now stops it (exit 2), as in `mocked` mode.
  `nova diagnose` reports such a hypothesis `INCONCLUSIVE`.
