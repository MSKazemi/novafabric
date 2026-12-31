---
section: Fixed
---
- Framework adapters: a call no longer raises `FileNotFoundError` when the working directory was removed. With
  `NOVAFABRIC_HOME` set it is captured there; otherwise it runs uncaptured and the loss is logged and counted.
