---
section: Fixed
---

- **The "install this extra" command now works for `uv tool` and pipx installs.** `nova serve`,
  `nova doctor --check-extras` and `nova doctor --check-server` printed `pip install 'novafabric[…]'`,
  which does not reach a tool's own environment and stops with `externally-managed-environment` on a
  distribution-managed Python. They now print `uv tool install …` or `pipx inject …`, carrying over
  the extras already recorded. Other installs see the same `pip` command as before.
