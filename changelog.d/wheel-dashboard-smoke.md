---
section: Added
---

- **CI starts the dashboard from an installed wheel.** `scripts/smoke_wheel_dashboard.py`, run
  with the Python of a venv that holds the wheel and its `serve` extra, captures a run, starts `nova serve`, requests the dashboard and topology pages with every script, style and font
  they name, and checks that the run is listed only with the token. Until now only the source tree
  was checked, which cannot show a file missing from the wheel.
