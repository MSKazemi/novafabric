---
section: Added
---

- **Mocked replay can serve model calls made over `aiohttp` (experimental, opt-in).** With
  `NOVA_CAPTURE_LEVEL=forensic`, capture records the response of a registry model call,
  streamed or not, as the workload reads it, and replay answers from the capsule without
  connecting. At every other level, the default included, no `aiohttp` response body is stored
  and the call is refused on replay, as before. `NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off` records
  no body at any level. Redirected responses, request bodies sent as `FormData`, files or
  iterators, and bodies read compressed are not recorded and are refused.
