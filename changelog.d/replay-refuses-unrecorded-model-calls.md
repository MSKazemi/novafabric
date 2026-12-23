---
section: Changed
---

- **Behaviour change: `nova replay` no longer sends a model request it has no recorded answer
  for.** A default (`mocked`) replay, also with `--require-faithful`, `--refuse-undeclared` or
  `--allow-request-changes`, and an `intervention` replay now refuse it before it leaves the
  process and fail with the divergence `unrecorded_model_call`; before, the request was sent,
  and one to a base URL replay did not know could end `status: success`, exit 0. This covers a
  `POST` through `httpx`, `aiohttp`, `urllib3` or `requests` to a path ending
  `/chat/completions`, `/completions`, `/responses`, `/embeddings`, `/messages`,
  `:generateContent` or `:streamGenerateContent` on any host (loopback and `HTTP_PROXY`
  included), or to a host of a recorded model call. **To send such calls as before, add
  `--permissive`** (now also accepted with `--mode intervention`): each one is printed and
  counted. A `POST` to one of those paths that runs no model, including into a test transport,
  is refused too. `nova diagnose` reports an intervention whose call was refused or sent live as
  inconclusive. What stays undetected is listed in
  [replay modes](docs/architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304).
