---
section: Changed
---

- **Below the `forensic` capture level, A2A capsules and failed adapter and `@agent` runs keep less
  text.** `a2a-tasks.jsonl` holds `input_digest` and `result_digest` (and the task `state`) instead of
  the task input and result, and `error.message` in the manifest of a failed `@agent`, LangGraph,
  Google ADK or OpenAI Agents run is `(not recorded at this capture level)`; `error.type` is unchanged.
  To keep the content, capture with `NOVA_CAPTURE_LEVEL=forensic`. Existing capsules are not changed.
