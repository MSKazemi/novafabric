---
section: Fixed
---

- **A mocked replay refuses a damaged tool record instead of answering `None`.** A record marked
  servable whose `result` had no `value` was served as `None`, and the replay could succeed. It now
  diverges as `tool_result_not_servable`. This covers `record.tool`, Google ADK, OpenAI Agents,
  LangChain and Pydantic AI tools.
