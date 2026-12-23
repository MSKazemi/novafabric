---
section: Fixed
---

- The urllib3 Bedrock hook, the LangGraph adapter, the MLflow run lookup and the tool
  argument check no longer fail when an exception's `__str__` raises; the message reads
  `(unprintable <type>)`.
