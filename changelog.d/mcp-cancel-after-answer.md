---
section: Fixed
---
- A cancellation or timeout that arrives after an MCP `call_tool` answer, while capture is still finishing the record, no longer loses the answer on Python 3.13 and later: the call returns it and the task is cancelled at its next await. On Python 3.12 the cancellation is still raised from the call, as before. A call that runs as its own task (`create_task`, `gather`) still ends cancelled.
