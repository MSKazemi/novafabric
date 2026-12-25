---
section: Fixed
---

- **A redirect answer that is not followed is recorded as a failed model call** (works today). The
  `httpx`, `httpx2`, `requests`, `aiohttp` and `urllib3` hooks recorded any status below 400 as
  `success`, so a 301 to 308 answer the client did not follow read as an answer from the model. The
  record is kept, now with `status: error`; a followed redirect is still one successful call. On the
  Ollama `httpx` surface, mocked replay could serve the next recorded answer in place of the
  redirect; it now refuses that call, as it does other failed Ollama calls. Capsules recorded
  earlier do not change. `nova api-proxy`, which does not follow redirects, records a 3xx answer
  with `status: error` too.
