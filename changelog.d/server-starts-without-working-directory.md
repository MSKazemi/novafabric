---
section: Fixed
---

- **The server starts when its working directory has been deleted, and refuses deletes** (works
  today). It failed at start-up with `FileNotFoundError`. The legacy hold location
  `./.novafabric/registries` cannot be located then, so deletes and purges are refused as an active
  legal hold until the command or server is started in a directory that exists.
