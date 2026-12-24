---
section: Fixed
---

- **The experimental Langfuse adapter now reads `LANGFUSE_BASE_URL`.**
  `novafabric.adapters.resolve_prompt_uri` treats it, or the older `LANGFUSE_HOST`, as configured.
  It still makes no network call and reads nothing from Langfuse.
