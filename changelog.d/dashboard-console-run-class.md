---
section: Changed
---

- **The command classification says which commands a server can run.** The 50 commands whose
  Commands-tab form offers **Run on the server** and that have no panel of their own were classed as
  copy-only. `commandParity.json` now gives them the class `console-run`, and
  [`docs/capabilities.md`](docs/capabilities.md) lists them as **builder with Run**. Running them still
  needs a server started with `--experimental --console-read` (experimental). Nothing in the dashboard
  or the API behaves differently.
