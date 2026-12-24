---
section: Changed
---

- **A captured Python process no longer imports SDKs its workload does not use** (works today).
  `nova capture -- python …` imported every installed SDK it can record (`openai`, `anthropic`, `mcp`,
  `requests`, `httpx`, `aiohttp`, …) before the workload started, only to patch it. Each is now
  patched when the workload imports it. The same calls are recorded. An SDK that becomes importable
  only after the workload changes `sys.path` is now recorded too. If a hook cannot patch its SDK at
  that moment, the workload goes on and `capture-health.json` counts the loss. Captures started inside a
  program with the Python API are unchanged.
