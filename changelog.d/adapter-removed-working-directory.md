---
section: Fixed
---

- Framework adapters: a call no longer raises `FileNotFoundError` when the working directory was
  removed. With `NOVAFABRIC_HOME` set it is captured there; otherwise it runs uncaptured and the
  loss is logged and counted. The LangGraph, OpenAI Agents, Google ADK, A2A and Bedrock AgentCore
  wrappers choose the directory when you wrap: wrapping inside a removed directory with neither a
  `data_dir` nor `NOVAFABRIC_HOME` still raises, and a wrapper made earlier records under the old
  path, creating it again.
