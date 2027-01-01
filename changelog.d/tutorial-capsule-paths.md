---
section: Fixed
---

- **Feature tour and "NovaFabric vs Langfuse": commands now point at where capsules are written.**
  Several commands read `capsules/<run_id>` while the captures before them wrote to the default store,
  `~/.novafabric/capsules`, so they answered "File not found" when run from anywhere else.
