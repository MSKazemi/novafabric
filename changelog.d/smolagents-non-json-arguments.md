---
section: Fixed
---
- At a payload capture level, the smolagents adapter now records a tool call whose arguments
  JSON cannot hold, such as a `NaN`, with a digest of the arguments. It dropped the whole
  record. Under a content policy, a failed run no longer says that a higher capture level
  would keep the error message.
