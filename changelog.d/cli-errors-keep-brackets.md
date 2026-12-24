---
section: Fixed
---

- **CLI error messages keep text in square brackets** (works today). Many commands printed an
  exception as console markup, so `pip install 'novafabric[extra]'` lost its `[extra]`. Every
  caught exception under `nova` is now printed as it is, and a test keeps it so.
