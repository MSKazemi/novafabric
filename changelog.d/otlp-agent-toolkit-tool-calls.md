---
section: Fixed
---

- **OTLP ingest records NeMo Agent Toolkit function calls as tool calls** (experimental). The
  toolkit exports its functions as OpenInference `CHAIN` spans, so they were read as agent spans:
  no tool call was recorded and the agent was named after the first function to finish. A
  `FUNCTION` span is now a tool call and the workflow names the agent. Function arguments and
  results are not recorded. Capsules already imported are unchanged; re-import the export to get
  the tool calls.
