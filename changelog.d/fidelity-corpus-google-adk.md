---
section: Added
---

- **The replay-fidelity corpus covers Google ADK** (S26): one `Runner.run_async` with a function
  tool, the NovaFabric tool plugin and a model class over the OpenAI SDK, at the `forensic` level.
  Mocked replay reproduces the recorded texts, function call and function response with no live
  call, and the tool body does not run. ADK's own Gemini model classes are not covered.
