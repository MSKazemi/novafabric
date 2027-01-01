---
section: Added
---
- **An OpenAI call made through `with_raw_response` records its token counts (experimental).** The record had the request only, so calls made by `langchain-openai` without streaming had no usage. It now has the response model, token counts, finish reason and response id. The reply text and tool-call requests are stored only when the run started with `NOVA_CAPTURE_LEVEL=forensic`. Mocked replay still refuses these calls and now names the method.
