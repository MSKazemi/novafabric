---
section: Changed
---

- **A captured Python process no longer imports SDKs its workload does not use** (works today).
  `nova capture -- python …` imported every installed SDK it can record (`openai`, `anthropic`, `mcp`,
  `requests`, `httpx`, `aiohttp`, …) before the workload started, only to patch it. Each is now
  patched when the workload imports it. The same calls are recorded. An SDK that becomes importable
  only after the workload changes `sys.path` is now recorded too. This holds however the SDK is loaded:
  by another import finder, lazily, or by code that executes the module itself. When the process ends,
  each SDK it loaded is checked: if one is not patched, or was patched only some time after its load,
  `capture-health.json` counts a lost record. A module of your own that only has the name of an SDK
  does not count. Each nested import takes two more stack frames in a captured process: a chain of
  imports can be 124 modules deep instead of 165 at Python's default recursion limit. Captures
  started inside a program with the Python API are unchanged.
