---
section: Security
---

- **The reason a tool call is not servable no longer holds content** (experimental). It is stored at
  every capture level, and could name a key of an argument or a result, or quote the text of an
  exception. It now names the declared parameter and the type that was found, for `record.tool`, Google
  ADK, LangChain, LangGraph `Command` and OpenAI Agents tools, and so does `replayability.json`. A
  LangChain input key the tool does not declare is listed as `(undeclared)`. Capsules captured before
  this change keep their text and replay as before; capture again to be rid of it.
