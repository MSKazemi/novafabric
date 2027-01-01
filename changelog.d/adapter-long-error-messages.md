---
section: Fixed
---
- The `@agent` decorator, the A2A and LangGraph adapters, and the adapters that share their
  capture core now keep at most 8,000 characters of an exception's message and say where it
  was cut. At a payload capture level, an exception that quoted a whole response body could
  make `capsule.yaml` larger than readers accept, so the capsule could not be opened.
