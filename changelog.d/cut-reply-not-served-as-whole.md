---
section: Fixed
---
- **Mocked replay no longer serves the start of a reply as the whole reply.** A `requests`, `httpx` or `aiohttp` reply that the captured run stopped reading is recorded with `complete: false` (the generic-wire record, experimental). Replay ignored that and ended the body cleanly, so a run that read further got a shortened or empty reply with status 200 and no error. It now gets what was recorded and then the library's broken-connection error. A replay that stops reading where the captured run did is unchanged, and no capsule is newly refused.
